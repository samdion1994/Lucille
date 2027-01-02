"""Tests for the integrated Floorplan code viewer UI module (ui/98-code-viewer.js)."""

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

CODE_VIEWER_JS = LUCILLE_UI / "98-code-viewer.js"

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
        f"node failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    return json.loads(proc.stdout)


def test_code_viewer_bundled_and_csp_hashed(db: Path, repo: Path) -> None:
    """98-code-viewer.js is auto-bundled when code_viewer=True and CSP-hashed."""
    graph = build_graph(load_scan(db), repo)
    html = render_page(
        graph,
        server={
            "token": "test-token",
            "source": True,
            "graphSha": "sha-1234",
        },
        code_viewer=True,
    )

    assert 'window.FLOORPLAN_FEATURES={"codeViewer":true};' in html
    assert "/* ui/98-code-viewer.js */" in html
    assert "window.ZL_OPEN_CODE" in html
    assert "window.ZL_CODE_VIEWER" in html

    csp_match = _CSP_RE.search(html)
    assert csp_match is not None
    csp = csp_match.group(1)
    assert "connect-src 'self'" in csp

    script_bodies = _extract_scripts(html)
    assert any("/* ui/98-code-viewer.js */" in body for body in script_bodies)
    for body in script_bodies:
        norm = body.replace("\r\n", "\n").replace("\r", "\n")
        digest = base64.b64encode(
            hashlib.sha256(norm.encode("utf-8")).digest()
        ).decode()
        assert f"'sha256-{digest}'" in csp


def test_code_viewer_omitted_by_default(db: Path, repo: Path) -> None:
    """Default render_page(graph) omits code-viewer assets (while keeping code search bundled) and sets codeViewer=false."""
    graph = build_graph(load_scan(db), repo)
    html = render_page(graph)

    assert 'window.FLOORPLAN_FEATURES={"codeViewer":false};' in html
    assert "/* ui/98-code-viewer.js */" not in html
    assert "/* ui/99-code-search.js */" in html
    assert "/* ui/99b-sequence-view.js */" not in html
    assert "/* ui/99b-sequence-view.css */" not in html
    assert not re.search(r"window\.ZL_OPEN_CODE\s*=\s*[^=]", html)


def test_code_viewer_static_csp_and_no_forbidden_patterns() -> None:
    """98-code-viewer.js obeys strict CSP (no inline handlers, eval, or external URLs)."""
    src = CODE_VIEWER_JS.read_text("utf-8")
    assert not re.search(r"\bon(?:click|change|input|keydown)\s*=", src, re.IGNORECASE)
    assert "javascript:" not in src
    assert "eval(" not in src
    assert "new Function" not in src
    assert not re.search(r"https?://", src)
    assert "</script" not in src.lower()


def test_code_viewer_css_hidden_and_narrow_header() -> None:
    """Drawer enforces [hidden] display:none !important and narrow-drawer header wrapping."""
    src = CODE_VIEWER_JS.read_text("utf-8")
    assert re.search(
        r"#zl-code-drawer\s+\[hidden\]\s*\{\s*display:\s*none\s*!important;\s*\}",
        src,
    )
    assert "container-type: inline-size;" in src
    assert "@container (max-width: 860px)" in src


def test_code_viewer_js_syntax_valid() -> None:
    """98-code-viewer.js parses cleanly with `node --check`."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    proc = subprocess.run(
        [node, "--check", str(CODE_VIEWER_JS)],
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

const observers = [];
class MockMutationObserver {
  constructor(cb) { this.cb = cb; this.target = null; }
  observe(target, opts) { this.target = target; this.opts = opts; observers.push(this); }
  disconnect() { this.target = null; }
}
function notifyChildMutation(parent, added, removed) {
  for (const obs of observers) {
    if (obs.target === parent) {
      obs.cb([{ type: 'childList', target: parent, addedNodes: added, removedNodes: removed }]);
    }
  }
}

function makeEl(tag) {
  const attrs = new Map();
  const classes = new Set();
  const listeners = new Map();
  const children = [];
  const styleMap = new Map();
  const el = {
    tagName: String(tag || 'DIV').toUpperCase(),
    id: '',
    hidden: false,
    tabIndex: 0,
    value: '',
    textContent: '',
    _innerHTML: '',
    dataset: {},
    isConnected: true,
    offsetParent: {},
    clientHeight: 600,
    scrollTop: 0,
    scrollLeft: 0,
    children,
    style: {
      setProperty(k, v) { styleMap.set(k, v); },
      removeProperty(k) { styleMap.delete(k); },
      getPropertyValue(k) { return styleMap.get(k) || ''; },
    },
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
      notifyChildMutation(el, [c], []);
      return c;
    },
    removeChild(c) {
      const idx = children.indexOf(c);
      if (idx >= 0) children.splice(idx, 1);
      if (c.id && byId.get(c.id) === c) byId.delete(c.id);
      c.parentNode = null;
      notifyChildMutation(el, [], [c]);
      return c;
    },
    remove() { if (el.parentNode) el.parentNode.removeChild(el); },
    insertBefore(c) { children.push(c); c.parentNode = el; return c; },
    _listeners: listeners,
    addEventListener(ev, fn) {
      if (!listeners.has(ev)) listeners.set(ev, []);
      listeners.get(ev).push(fn);
    },
    click() {
      el._clicked = (el._clicked || 0) + 1;
      const ev = { target: el, preventDefault() {}, stopPropagation() {} };
      for (const fn of (listeners.get('click') || [])) fn(ev);
    },
    focus() { document.activeElement = el; el._focused = (el._focused || 0) + 1; },
    select() {},
    scrollTo(opts) { el.scrollTop = opts && typeof opts.top === 'number' ? opts.top : 0; },
    getBoundingClientRect() { return { width: 680, height: 600, top: 40, bottom: 200 }; },
    contains(other) { return other === el || children.some((c) => c === other || (c.contains && c.contains(other))); },
    closest() { return null; },
    querySelector(sel) {
      const mRole = sel.match(/^\[data-role="([^"]+)"\]$/);
      if (mRole) {
        if (!el._roles) el._roles = new Map();
        if (!el._roles.has(mRole[1])) {
          const child = makeEl(mRole[1].includes('input') || mRole[1].includes('filter') ? 'input' : 'div');
          el.appendChild(child);
          el._roles.set(mRole[1], child);
        }
        return el._roles.get(mRole[1]);
      }
      const mAct = sel.match(/^\[data-act="([^"]+)"\]$/);
      if (mAct) {
        if (!el._acts) el._acts = new Map();
        if (!el._acts.has(mAct[1])) {
          const child = makeEl('button');
          child.dataset.act = mAct[1];
          el.appendChild(child);
          el._acts.set(mAct[1], child);
        }
        return el._acts.get(mAct[1]);
      }
      return null;
    },
    querySelectorAll() { return []; },
    insertAdjacentHTML() {},
    get innerHTML() { return el._innerHTML; },
    set innerHTML(v) { el._innerHTML = String(v); },
  };
  return el;
}

const byId = new Map();
const head = makeEl('head');
const body = makeEl('body');
const documentElement = makeEl('html');
const document = {
  head,
  body,
  documentElement,
  activeElement: body,
  createElement(tag) { return makeEl(tag); },
  getElementById(id) { return byId.get(id) || null; },
  addEventListener() {},
};

const panelSections = { item: [] };
const scListeners = new Map();
const toasts = [];
const storeMem = new Map();
const graph = {
  meta: { root: '/repo' },
  files: [
    { p: 'cbl/ORDMAIN.cbl', name: 'ORDMAIN', l: 'COBOL', kind: 'program', loc: 120, s: [['1000-MAIN', 'function', 42]] },
    { p: 'cbl/ORDCALC.cbl', name: 'ORDCALC', l: 'COBOL', kind: 'program', loc: 80 },
    { p: 'cpy/ORDREC.cpy', name: 'ORDREC', l: 'COBOL', kind: 'copybook', loc: 25 },
    { p: 'jcl/ORDJOB.jcl', name: 'ORDJOB', l: 'JCL', kind: 'job', loc: 40 },
    { p: 'jcl/ORDPROC.proc', name: 'ORDPROC', l: 'JCL', kind: 'proc', loc: 30 },
  ],
  routes: [{ f: 'cbl/ORDMAIN.cbl', l: 15, m: 'TRAN', p: 'ORD1', name: 'Order entry' }],
  datasets: [
    {
      name: 'PROD.ORDERS',
      layouts: [{ source: { path: 'cpy/ORDREC.cpy', line: 10, text: '       01  ORD-REC.\n           05  ORD-ID PIC 9(5).', more: true } }],
    },
  ],
  devres: [
    {
      name: 'ORDERS_TBL',
      file: 'ddl/ORDERS.sql',
      schema: { source: 'ddl/ORDERS.sql', text: 'CREATE TABLE ORDERS (ID INT PRIMARY KEY);' },
    },
  ],
  code: {
    'cbl/ORDMAIN.cbl': {
      calls: [['ORDCALC', [55], 'cbl/ORDCALC.cbl']],
      copies: [['ORDREC', [12], 'cpy/ORDREC.cpy']],
      data: [['PROD.ORDERS', 'dataset', 'write', [70]]],
      complexity: { max: 8, total: 14, procedures: 3, worst: '1000-MAIN' },
    },
  },
  rules: {
    'cbl/ORDMAIN.cbl': {
      rules: [['Order total must be positive', 'validation', 62, 'message', '1000-MAIN', null]],
    },
  },
};

const SC = {
  graph,
  state: { chipEls: new Map() },
  store: {
    get(k, d) { return storeMem.has(k) ? storeMem.get(k) : d; },
    set(k, v) { storeMem.set(k, v); },
  },
  editorUrl(p, line) { return `vscode://file/repo/${p}:${line || 1}`; },
  copy() { return Promise.resolve(true); },
  toast(msg) { toasts.push(String(msg || '')); },
  closeMenus() {},
  on(ev, fn) {
    if (!scListeners.has(ev)) scListeners.set(ev, []);
    scListeners.get(ev).push(fn);
  },
  info(id) {
    if (id.startsWith('f:')) {
      const f = graph.files.find((x) => x.p === id.slice(2));
      return f ? { type: 'file', name: f.name, f, path: f.p } : { type: 'unknown' };
    }
    if (id.startsWith('r:')) {
      const r = graph.routes[+id.slice(2)];
      return r ? { type: 'route', name: r.name, r, f: graph.files[0] } : { type: 'unknown' };
    }
    if (id.startsWith('s:')) {
      return { type: 'symbol', name: '1000-MAIN', f: graph.files[0], s: ['1000-MAIN', 'function', 42] };
    }
    return { type: 'node', name: 'Batch' };
  },
  addPanelSection(where, fn) { (panelSections[where] ||= []).push(fn); },
};

const windowListeners = new Map();
const window = {
  Floorplan: SC,
  innerWidth: 1280,
  innerHeight: 800,
  matchMedia() { return { matches: false }; },
  addEventListener(ev, fn) {
    if (!windowListeners.has(ev)) windowListeners.set(ev, []);
    windowListeners.get(ev).push(fn);
  },
};

const sandbox = {
  window,
  document,
  MutationObserver: MockMutationObserver,
  AbortController,
  Blob: typeof Blob !== 'undefined' ? Blob : function MockBlob(parts) { this.parts = parts; },
  URL: {
    createObjectURL() { return 'blob:mock-url'; },
    revokeObjectURL() {},
  },
  requestAnimationFrame(fn) { fn(); return 1; },
  cancelAnimationFrame() {},
  setTimeout,
  clearTimeout,
  Map,
  Set,
  WeakSet,
  RegExp,
  Promise,
  Error,
  Object,
  Array,
  Number,
  String,
  Boolean,
  Math,
  encodeURIComponent,
  decodeURIComponent,
  console,
};

const src = fs.readFileSync(CODE_PATH, 'utf8');
vm.runInNewContext(src, sandbox);
"""


def test_code_viewer_pure_helpers_tokenizer_and_xrefs() -> None:
    """Syntax highlighter, cross-refs, find marks, path normalization, and offline lookup work cleanly."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
const api = window.ZL_CODE_VIEWER;
const inn = api._internal;

// 1. Path normalization
const normPaths = [
  inn.normalizePath('f:cbl/ORDMAIN.cbl'),
  inn.normalizePath('./cbl\\ORDMAIN.cbl'),
  inn.normalizePath('m:cpy/ORDREC.cpy'),
];

// 2. Language detection
const langs = [
  inn.detectLang('COBOL', 'program', 'cbl/A.cbl'),
  inn.detectLang('JCL', 'job', 'jcl/B.jcl'),
  inn.detectLang('PL/I', 'program', 'pli/C.pli'),
  inn.detectLang('assembler', 'program', 'asm/D.asm'),
  inn.detectLang('definition', 'bms', 'bms/E.bms'),
  inn.detectLang('definition', 'ddl', 'ddl/F.sql'),
  inn.detectLang('definition', 'csd', 'csd/G.csd'),
  inn.detectLang('definition', 'dbd', 'ims/H.dbd'),
  inn.detectLang('REXX', 'exec', 'rexx/I.rexx'),
];

// 3. Syntax highlighting + XSS escaping across languages
const cobolHtml = api.highlightText(
  "000100* COMMENT <script>alert(1)</script>\n" +
  "000200 PROCEDURE DIVISION.\n" +
  "000300 1000-MAIN.\n" +
  "000400     EXEC CICS LINK PROGRAM('ORDCALC') END-EXEC.\n" +
  "000500     MOVE 'OK & <GOOD>' TO WS-FLAG.                               ID000005",
  'COBOL'
);
const jclHtml = api.highlightText(
  "//* DAILY ORDER JOB\n//STEP010  EXEC PGM=ORDMAIN,PARM='PROD'\n//OUT      DD   DSN=&HLQ..ORDERS,DISP=SHR",
  'JCL'
);
const sqlHtml = api.highlightText(
  "-- comment\nCREATE TABLE ORDERS (ID INTEGER NOT NULL);",
  'SQL'
);

// 4. Cross-references (balanced quotes, no self-link, COBOL & JCL)
const cobolCallLine = "           CALL 'ORDCALC' USING 'LITERAL'.";
const cobolCallSpans = inn.findCrossRefSpans(cobolCallLine, 'COBOL', 'cbl/ORDMAIN.cbl');
const cobolCallHtml = inn.highlightLine(cobolCallLine, 'COBOL', 'cbl/ORDMAIN.cbl');
const cobolCopySpans = inn.findCrossRefSpans("       COPY ORDREC.", 'COBOL', 'cbl/ORDMAIN.cbl');
const cobolSelfSpans = inn.findCrossRefSpans("           CALL 'ORDMAIN'.", 'COBOL', 'cbl/ORDMAIN.cbl');
const jclPgmSpans = inn.findCrossRefSpans("//STEP010  EXEC PGM=ORDMAIN", 'JCL', 'jcl/ORDJOB.jcl');
const jclProcSpans = inn.findCrossRefSpans("//STEP020  EXEC PROC=ORDPROC", 'JCL', 'jcl/ORDJOB.jcl');

// 5. Find marks across tag boundaries & HTML entities
const rawJcl = "//STEP010  EXEC PGM=ORDMAIN";
const hiJcl = inn.highlightLine(rawJcl, 'JCL', 'jcl/ORDJOB.jcl');
const markedJcl = inn.applyFindMarks(hiJcl, rawJcl, 'pgm=ordmain', false, 16);

const rawEsc = "IF A < B & C > D";
const hiEsc = inn.highlightLine(rawEsc, 'COBOL', '');
const markedEsc = inn.applyFindMarks(hiEsc, rawEsc, '< B &', false, 5);

// 6. Query locator (prefers word boundary over substring)
const located = inn.locateQueryInLines(
  ['05 ORD-ID-EXT PIC X.', '05 ORD-ID PIC 9(5).', 'MOVE ORD-ID TO OUT.'],
  10,
  'ORD-ID'
);

// 7. Embedded excerpt lookup
const exDataset = inn.findEmbeddedExcerpt('cpy/ORDREC.cpy', {});
const exDevres = inn.findEmbeddedExcerpt('ddl/ORDERS.sql', {});
const exOpt = inn.findEmbeddedExcerpt('cbl/ORDMAIN.cbl', { embeddedText: 'MOVE 1 TO X.', embeddedLine: 50 });
const exMiss = inn.findEmbeddedExcerpt('cbl/ORDCALC.cbl', {});

// 8. Map panel section registration
const secFile = panelSections.item[0]('f:cbl/ORDMAIN.cbl');
const secRoute = panelSections.item[0]('r:0');
const secSym = panelSections.item[0]('s:cbl/ORDMAIN.cbl#0');
const secNode = panelSections.item[0]('n:batch');

console.log(JSON.stringify({
  exports: Object.keys(api).sort(),
  hasGlobalOpen: typeof window.ZL_OPEN_CODE === 'function',
  normPaths,
  langs,
  cobolHtml,
  jclHtml,
  sqlHtml,
  cobolCallSpans,
  cobolCallHtml,
  cobolCopySpans,
  cobolSelfSpans,
  jclPgmSpans,
  jclProcSpans,
  markedJcl,
  markedEsc,
  located,
  exDataset,
  exDevres,
  exOpt,
  exMiss,
  secFileTop: Boolean(secFile && secFile.top),
  secRouteHtml: secRoute ? secRoute.html : '',
  secSymHtml: secSym ? secSym.html : '',
  secNode,
}));
"""
    )
    out = _node_run(script)

    assert out["hasGlobalOpen"] is True
    assert set(out["exports"]) >= {
        "open",
        "close",
        "isOpen",
        "handleKeydown",
        "clearCache",
        "highlightText",
    }
    assert out["normPaths"] == [
        "cbl/ORDMAIN.cbl",
        "cbl/ORDMAIN.cbl",
        "cpy/ORDREC.cpy",
    ]
    assert out["langs"] == [
        "COBOL",
        "JCL",
        "PL/I",
        "HLASM",
        "BMS",
        "SQL",
        "CSD",
        "DBD",
        "REXX",
    ]

    cobol_html = str(out["cobolHtml"])
    assert "<script>" not in cobol_html
    assert "&lt;script&gt;" in cobol_html
    assert 'class="zl-cv-seq"' in cobol_html
    assert 'class="zl-tok-comment"' in cobol_html
    assert 'class="zl-tok-heading"' in cobol_html
    assert 'class="zl-tok-label"' in cobol_html
    assert 'class="zl-tok-exec"' in cobol_html
    assert 'class="zl-tok-keyword"' in cobol_html
    assert 'class="zl-tok-string"' in cobol_html
    assert 'class="zl-cv-id"' in cobol_html

    jcl_html = str(out["jclHtml"])
    assert 'class="zl-tok-comment"' in jcl_html
    assert 'class="zl-tok-label"' in jcl_html
    assert 'class="zl-tok-keyword"' in jcl_html
    assert 'class="zl-tok-type"' in jcl_html
    assert 'class="zl-tok-var"' in jcl_html

    sql_html = str(out["sqlHtml"])
    assert 'class="zl-tok-keyword"' in sql_html
    assert 'class="zl-tok-type"' in sql_html

    # Balanced-quote cross-refs: 'ORDCALC' is wrapped cleanly and 'LITERAL' stays a string token
    assert len(out["cobolCallSpans"]) == 1
    assert out["cobolCallSpans"][0]["path"] == "cbl/ORDCALC.cbl"
    assert 'data-xref-path="cbl/ORDCALC.cbl"' in str(out["cobolCallHtml"])
    assert '<span class="zl-tok-string">&#39;LITERAL&#39;</span>' in str(
        out["cobolCallHtml"]
    ) or "<span class=\"zl-tok-string\">'LITERAL'</span>" in str(out["cobolCallHtml"])
    assert len(out["cobolCopySpans"]) == 1
    assert out["cobolCopySpans"][0]["path"] == "cpy/ORDREC.cpy"
    assert out["cobolSelfSpans"] == []
    assert out["jclPgmSpans"][0]["path"] == "cbl/ORDMAIN.cbl"
    assert out["jclProcSpans"][0]["path"] == "jcl/ORDPROC.proc"

    # Cross-tag find marks preserve button/span tags and mark all matched pieces
    marked_jcl = str(out["markedJcl"])
    assert '<mark class="zl-cv-mark is-cur">PGM</mark>' in marked_jcl
    assert '<mark class="zl-cv-mark is-cur">=</mark>' in marked_jcl
    assert '<mark class="zl-cv-mark is-cur">ORDMAIN</mark>' in marked_jcl
    assert 'data-xref-path="cbl/ORDMAIN.cbl"' in marked_jcl

    marked_esc = str(out["markedEsc"])
    assert '<mark class="zl-cv-mark is-cur">&lt; B &amp;</mark>' in marked_esc

    # Word-boundary match lines (11, 12) come before substring-only line (10)
    assert out["located"] == [11, 12]

    # Embedded excerpt fallback
    assert out["exDataset"]["startLine"] == 10
    assert "ORD-REC" in out["exDataset"]["text"]
    assert "CREATE TABLE ORDERS" in out["exDevres"]["text"]
    assert out["exOpt"]["startLine"] == 50
    assert out["exMiss"] is None

    # Map panel sections
    assert out["secFileTop"] is True
    assert "L15" in str(out["secRouteHtml"])
    assert "L42" in str(out["secSymHtml"])
    assert out["secNode"] is None


def test_code_viewer_open_close_and_escape_hierarchy() -> None:
    """Opening offline excerpt/summary, Escape hierarchy, and focus restoration work cleanly."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
const trigger = makeEl('button');
document.activeElement = trigger;

// Open file with embedded dataset layout excerpt (static mode: no FLOORPLAN_SERVER)
window.ZL_OPEN_CODE('f:cpy/ORDREC.cpy', { line: 10, triggerEl: trigger, context: 'Layout · PROD.ORDERS' });
const openAfterExcerpt = window.ZL_CODE_VIEWER.isOpen();

// Trigger Ctrl+F to open find bar, then Escape closes find bar (viewer stays open)
const mkEv = (key, extra = {}) => ({
  key,
  ctrlKey: false,
  metaKey: false,
  altKey: false,
  shiftKey: false,
  preventDefault() { this._prevented = true; },
  stopPropagation() { this._stopped = true; },
  stopImmediatePropagation() { this._imm = true; },
  ...extra,
});

const evFind = mkEv('f', { ctrlKey: true });
const consumedFind = window.ZL_CODE_VIEWER.handleKeydown(evFind);

const evEsc1 = mkEv('Escape');
const consumedEsc1 = window.ZL_CODE_VIEWER.handleKeydown(evEsc1);
const openAfterEsc1 = window.ZL_CODE_VIEWER.isOpen();

// Second Escape closes drawer and restores focus to trigger
const evEsc2 = mkEv('Escape');
const consumedEsc2 = window.ZL_CODE_VIEWER.handleKeydown(evEsc2);
const openAfterEsc2 = window.ZL_CODE_VIEWER.isOpen();
const restoredFocus = document.activeElement === trigger;

// Open file without excerpt -> renders offline metadata summary without throwing
window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl');
const openSummary = window.ZL_CODE_VIEWER.isOpen();
window.ZL_CODE_VIEWER.close(false);
const openAfterClose = window.ZL_CODE_VIEWER.isOpen();

console.log(JSON.stringify({
  openAfterExcerpt,
  consumedFind,
  consumedEsc1,
  openAfterEsc1,
  consumedEsc2,
  openAfterEsc2,
  restoredFocus,
  openSummary,
  openAfterClose,
}));
"""
    )
    out = _node_run(script)
    assert out == {
        "openAfterExcerpt": True,
        "consumedFind": True,
        "consumedEsc1": True,
        "openAfterEsc1": True,
        "consumedEsc2": True,
        "openAfterEsc2": False,
        "restoredFocus": True,
        "openSummary": True,
        "openAfterClose": False,
    }


def test_code_viewer_highlight_text_definition_lang_hints() -> None:
    """highlightText recognizes DBD, BMS, MFS, CSD, PSB, and DDL passed as langHint."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
const api = window.ZL_CODE_VIEWER;
console.log(JSON.stringify({
  dbd: api.highlightText("CUSTDBD  DBD NAME=CUSTDB,ACCESS=HDAM\n         SEGM NAME=CUSTOMER,BYTES=100", 'DBD'),
  bms: api.highlightText("ORDMAP   DFHMSD TYPE=MAP,LANG=COBOL", 'BMS'),
  mfs: api.highlightText("FMT1     FMT\n         DFLD 'HELLO'", 'MFS'),
  csd: api.highlightText("DEFINE TRANSACTION(ORD1) GROUP(SHOP) PROGRAM(ORDMAIN)", 'CSD'),
  psb: api.highlightText("         PCB TYPE=DB,DBDNAME=CUSTDB", 'PSB'),
  ddl: api.highlightText("CREATE TABLE CUST (ID INTEGER NOT NULL);", 'DDL'),
}));
"""
    )
    out = _node_run(script)
    assert 'class="zl-tok-exec"' in str(out["dbd"])
    assert 'class="zl-tok-type"' in str(out["dbd"])
    assert 'class="zl-tok-exec"' in str(out["bms"])
    assert 'class="zl-tok-exec"' in str(out["mfs"])
    assert 'class="zl-tok-keyword"' in str(out["csd"])
    assert 'class="zl-tok-exec"' in str(out["csd"])
    assert 'class="zl-tok-exec"' in str(out["psb"])
    assert 'class="zl-tok-keyword"' in str(out["ddl"])
    assert 'class="zl-tok-type"' in str(out["ddl"])


def test_code_viewer_find_and_goto_enter_not_blocked_in_capture() -> None:
    """Enter/Shift+Enter reach Find and Go-to-line inputs while still isolating map hotkeys."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
window.ZL_OPEN_CODE('f:cpy/ORDREC.cpy', {
  embeddedText: '       01  ORD-REC.\n           05  ORD-ID PIC 9(5).\n           05  ORD-NAME PIC X(20).',
  embeddedLine: 10,
});

const drawer = document.getElementById('zl-code-drawer');
const findInput = drawer.querySelector('[data-role="find-input"]');
const findStat = drawer.querySelector('[data-role="find-stat"]');
const gotoBar = drawer.querySelector('[data-role="goto-bar"]');
const gotoInput = drawer.querySelector('[data-role="goto-input"]');
const viewport = drawer.querySelector('[data-role="viewport"]');

function dispatchKey(target, key, extra = {}) {
  const ev = {
    key,
    target,
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    shiftKey: false,
    _stopped: false,
    _imm: false,
    _prevented: false,
    preventDefault() { this._prevented = true; },
    stopPropagation() { this._stopped = true; },
    stopImmediatePropagation() { this._stopped = true; this._imm = true; },
    ...extra,
  };
  // 1. Capture phase on window (mirrors 95-stitch-shell.js + 98-code-viewer.js)
  const consumed = window.ZL_CODE_VIEWER.handleKeydown(ev);
  if (ev._stopped) return { consumed, reachedTarget: false, bubbledToWindow: false };
  // 2. Target phase on focused input
  let reachedTarget = false;
  for (const fn of (target._listeners.get('keydown') || [])) {
    reachedTarget = true;
    fn(ev);
  }
  if (ev._stopped) return { consumed, reachedTarget, bubbledToWindow: false };
  // 3. Bubble phase on drawer
  for (const fn of (drawer._listeners.get('keydown') || [])) {
    fn(ev);
  }
  return { consumed, reachedTarget, bubbledToWindow: !ev._stopped };
}

// Open Find with Ctrl+F, type query with 3 matches ("ORD") and fire input event
dispatchKey(viewport, 'f', { ctrlKey: true });
findInput.value = 'ORD';
for (const fn of (findInput._listeners.get('input') || [])) fn({});

setTimeout(() => {
  const statBefore = findStat.textContent;
  const enterFind = dispatchKey(findInput, 'Enter');
  const statAfterEnter = findStat.textContent;
  const shiftEnterFind = dispatchKey(findInput, 'Enter', { shiftKey: true });
  const statAfterShiftEnter = findStat.textContent;

  // Open Go-to-line with Ctrl+G, enter "12", press Enter
  dispatchKey(findInput, 'g', { ctrlKey: true });
  const gotoOpenBefore = !gotoBar.hidden;
  gotoInput.value = '12';
  const enterGoto = dispatchKey(gotoInput, 'Enter');
  const gotoOpenAfter = !gotoBar.hidden;

  console.log(JSON.stringify({
    statBefore,
    enterFind,
    statAfterEnter,
    shiftEnterFind,
    statAfterShiftEnter,
    gotoOpenBefore,
    enterGoto,
    gotoOpenAfter,
  }));
}, 100);
"""
    )
    out = _node_run(script)
    assert out["statBefore"] == "1 / 3"
    assert out["enterFind"] == {
        "consumed": True,
        "reachedTarget": True,
        "bubbledToWindow": False,
    }
    assert out["statAfterEnter"] == "2 / 3"
    assert out["shiftEnterFind"] == {
        "consumed": True,
        "reachedTarget": True,
        "bubbledToWindow": False,
    }
    assert out["statAfterShiftEnter"] == "1 / 3"
    assert out["gotoOpenBefore"] is True
    assert out["enterGoto"] == {
        "consumed": True,
        "reachedTarget": True,
        "bubbledToWindow": False,
    }
    assert out["gotoOpenAfter"] is False


def test_code_viewer_free_format_cobol_and_extension_alignment() -> None:
    """File-level fixed/free COBOL detection preserves col-1 labels & verbs and aligns extensions."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
const api = window.ZL_CODE_VIEWER;
const inn = api._internal;

const freeLines = [
  'IDENTIFICATION DIVISION.',
  'PROGRAM-ID. FREEPROG.',
  'PROCEDURE DIVISION.',
  'UPDATE-ACCOUNT.',
  'ACCEPT WS-INPUT.',
  'RETURN SORT-FILE.',
  'SEARCH ALL TBL.',
  'STRING A DELIMITED BY SIZE INTO B.',
  'DELETE CUST-FILE.',
  'DIVIDE A BY B GIVING C.',
  '        MOVE 1 TO WS-DEEP.',
  'GOBACK.',
];
const fixedLines = [
  '000100 IDENTIFICATION DIVISION.',
  '000200* FIXED COMMENT',
  '000300 PROCEDURE DIVISION.',
  '000400 1000-MAIN.',
  '000500     MOVE 1 TO WS-A.',
];
const directiveFree = [
  '      >>SOURCE FORMAT IS FREE',
  '000100 PROCEDURE DIVISION.',
];

const freeHtml = api.highlightText(freeLines.join('\n'), 'COBOL');
const singleUpdate = api.highlightText('UPDATE-ACCOUNT.', 'COBOL');
const singleAccept = api.highlightText('ACCEPT WS-INPUT.', 'COBOL');

console.log(JSON.stringify({
  detectFree: inn.detectFixedCobolFile(freeLines),
  detectFixed: inn.detectFixedCobolFile(fixedLines),
  detectDirectiveFree: inn.detectFixedCobolFile(directiveFree),
  freeHasSeq: freeHtml.includes('zl-cv-seq'),
  freeHasUpdateLabel: freeHtml.includes('<span class="zl-tok-label">UPDATE-ACCOUNT.</span>'),
  freeHasAcceptKw: freeHtml.includes('<span class="zl-tok-keyword">ACCEPT</span>'),
  singleUpdateHasSeq: singleUpdate.includes('zl-cv-seq'),
  singleAcceptHasSeq: singleAccept.includes('zl-cv-seq'),
  exts: {
    cntl: inn.detectLang('', '', 'jcl/RUN.cntl'),
    mlc: inn.detectLang('', '', 'asm/UTIL.mlc'),
    copy: inn.detectLang('', '', 'cpy/REC.copy'),
    inc: inn.detectLang('', '', 'pli/COMMON.inc'),
    cut: inn.detectLang('', '', 'tests/ORDMAIN.cut'),
  },
}));
"""
    )
    out = _node_run(script)
    assert out["detectFree"] is False
    assert out["detectFixed"] is True
    assert out["detectDirectiveFree"] is False
    assert out["freeHasSeq"] is False
    assert out["freeHasUpdateLabel"] is True
    assert out["freeHasAcceptKw"] is True
    assert out["singleUpdateHasSeq"] is False
    assert out["singleAcceptHasSeq"] is False
    assert out["exts"] == {
        "cntl": "JCL",
        "mlc": "HLASM",
        "copy": "COBOL",
        "inc": "PL/I",
        "cut": "COBOL",
    }


def test_code_viewer_comment_safe_and_expanded_xrefs() -> None:
    """Inline comments never become xref buttons, and SQL INCLUDE/CSD/PSB/HLASM xrefs resolve."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
graph.files.push(
  { p: 'bms/ORDMAP.bms', name: 'ORDMAP', l: 'definition', kind: 'bms', loc: 30 },
  { p: 'ims/CUSTDB.dbd', name: 'CUSTDB', l: 'definition', kind: 'dbd', loc: 25 },
  { p: 'csd/SHOP.csd', name: 'SHOP', l: 'definition', kind: 'csd', loc: 20 },
  { p: 'ims/ORDPSB.psb', name: 'ORDPSB', l: 'definition', kind: 'psb', loc: 15 },
  { p: 'asm/ORDASM.asm', name: 'ORDASM', l: 'assembler', kind: 'program', loc: 50 },
  { p: 'pli/ORDPLI.pli', name: 'ORDPLI', l: 'PL/I', kind: 'program', loc: 40 },
);
window.ZL_CODE_VIEWER.clearCache();
const inn = window.ZL_CODE_VIEWER._internal;

console.log(JSON.stringify({
  cobolCommentIgnored: inn.findCrossRefSpans("           MOVE 1 TO X *> CALL 'ORDCALC' COPY ORDREC", 'COBOL', 'cbl/ORDMAIN.cbl'),
  cobolSqlInc: inn.findCrossRefSpans('           EXEC SQL INCLUDE ORDREC END-EXEC.', 'COBOL', 'cbl/ORDMAIN.cbl'),
  pliCommentIgnored: inn.findCrossRefSpans('  /* CALL ORDCALC; %INCLUDE ORDREC; */ X = 1;', 'PL/I', 'pli/ORDPLI.pli'),
  pliSqlInc: inn.findCrossRefSpans('  EXEC SQL INCLUDE ORDREC;', 'PL/I', 'pli/ORDPLI.pli'),
  hlasmCallAndTrail: inn.findCrossRefSpans('         CALL ORDCALC   CALL ORDMAIN COPY ORDREC', 'HLASM', 'asm/ORDASM.asm'),
  hlasmLink: inn.findCrossRefSpans('LBL1     LINK EP=ORDCALC   LINK EP=ORDMAIN', 'HLASM', 'asm/ORDASM.asm'),
  hlasmXctl: inn.findCrossRefSpans('         XCTL EP=ORDCALC   XCTL EP=ORDMAIN', 'HLASM', 'asm/ORDASM.asm'),
  hlasmFullComment: inn.findCrossRefSpans('*        CALL ORDCALC', 'HLASM', 'asm/ORDASM.asm'),
  csdProgMapset: inn.findCrossRefSpans('DEFINE TRANSACTION(ORD1) PROGRAM(ORDMAIN) MAPSET(ORDMAP)', 'CSD', 'csd/SHOP.csd'),
  psbDbd: inn.findCrossRefSpans('         PCB TYPE=DB,DBDNAME=CUSTDB   DBDNAME=ORDMAIN', 'PSB', 'ims/ORDPSB.psb'),
  jclTrail: inn.findCrossRefSpans('//STEP010  EXEC PGM=ORDMAIN   COMMENT PGM=ORDCALC', 'JCL', 'jcl/ORDJOB.jcl'),
}));
"""
    )
    out = _node_run(script)
    assert out["cobolCommentIgnored"] == []
    assert [s["path"] for s in out["cobolSqlInc"]] == ["cpy/ORDREC.cpy"]
    assert out["pliCommentIgnored"] == []
    assert [s["path"] for s in out["pliSqlInc"]] == ["cpy/ORDREC.cpy"]
    assert [s["path"] for s in out["hlasmCallAndTrail"]] == ["cbl/ORDCALC.cbl"]
    assert [s["path"] for s in out["hlasmLink"]] == ["cbl/ORDCALC.cbl"]
    assert [s["path"] for s in out["hlasmXctl"]] == ["cbl/ORDCALC.cbl"]
    assert out["hlasmFullComment"] == []
    assert [s["path"] for s in out["csdProgMapset"]] == [
        "cbl/ORDMAIN.cbl",
        "bms/ORDMAP.bms",
    ]
    assert [s["path"] for s in out["psbDbd"]] == ["ims/CUSTDB.dbd"]
    assert [s["path"] for s in out["jclTrail"]] == ["cbl/ORDMAIN.cbl"]


def test_code_viewer_live_fetch_abort_line_centering_304_reload_and_search() -> None:
    """Live fetch uses ?line=N, guards stale catch/abort, handles 304/200/404 reload, ?format=raw, and /api/source/search."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
window.FLOORPLAN_SERVER = { token: 'tok-xyz', source: true, graphSha: 'sha-1' };

const calls = [];
let reloadMode = '304';
let searchMode = 'ok';
let rejectStaleFirst = null;

sandbox.fetch = (url, opts = {}) => {
  calls.push({ url, headers: opts.headers || {} });
  if (url.includes('STALE_ERR.cbl')) {
    return new Promise((_, rej) => { rejectStaleFirst = () => rej(new Error('late network error')); });
  }
  if (url.includes('format=raw')) {
    return Promise.resolve({ ok: true, status: 200, text: () => Promise.resolve('RAW SOURCE TEXT\n') });
  }
  if (url.startsWith('/api/source/search?')) {
    if (searchMode === 'bad_regex') {
      return Promise.resolve({ ok: false, status: 400, json: () => Promise.resolve({ error: 'invalid regex', code: 'bad_regex' }) });
    }
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({
        path: 'cbl/BIG.cbl',
        query: 'TOTAL',
        caseSensitive: false,
        regex: false,
        matches: [{ line: 4200, start: 11, end: 16 }, { line: 9500, start: 11, end: 16 }],
        totalMatches: 2,
        truncated: true,
      }),
    });
  }
  if (url.includes('path=cbl%2FBIG.cbl') && url.includes('line=9500')) {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({
        path: 'cbl/BIG.cbl', name: 'BIG', language: 'COBOL', kind: 'program', inMap: false,
        etag: 'W/"10-99"', mtimeMs: 1000, totalLines: 12000, startLine: 9498, endLine: 9501,
        hasMore: true, truncated: true,
        lines: ['       MOVE 1 TO A.', '       MOVE 2 TO B.', '       ADD TOTAL TO GRAND.', '       GOBACK.'],
        outline: [],
      }),
    });
  }
  if (url.includes('path=cbl%2FBIG.cbl') && url.includes('line=4200')) {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({
        path: 'cbl/BIG.cbl', name: 'BIG', language: 'COBOL', kind: 'program', inMap: false,
        etag: 'W/"10-99"', mtimeMs: 1000, totalLines: 12000, startLine: 4199, endLine: 4201,
        hasMore: true, truncated: true,
        lines: ['       MOVE 0 TO X.', '       ADD TOTAL TO SUM.', '       MOVE 1 TO Y.'],
        outline: [],
      }),
    });
  }
  if (url.includes('path=cbl%2FBIG.cbl') && opts.headers && opts.headers['If-None-Match']) {
    if (reloadMode === '304') {
      return Promise.resolve({ ok: false, status: 304 });
    }
    if (reloadMode === '200') {
      return Promise.resolve({
        ok: true, status: 200,
        json: () => Promise.resolve({
          path: 'cbl/BIG.cbl', name: 'BIG', language: 'COBOL', kind: 'program', inMap: false,
          etag: 'W/"11-101"', mtimeMs: 2000, totalLines: 12000, startLine: 4199, endLine: 4201,
          hasMore: true, truncated: true,
          lines: ['       MOVE 0 TO X.', '       ADD TOTAL TO UPDATED.', '       MOVE 1 TO Y.'],
          outline: [],
        }),
      });
    }
    return Promise.resolve({
      ok: false, status: 404,
      json: () => Promise.resolve({ error: 'Not found', code: 'not_found' }),
    });
  }
  return Promise.resolve({
    ok: true, status: 200,
    json: () => Promise.resolve({
      path: 'cbl/ORDMAIN.cbl', name: 'ORDMAIN', language: 'COBOL', kind: 'program', inMap: true,
      etag: 'W/"1-2"', mtimeMs: 100, totalLines: 2, startLine: 1, endLine: 2, hasMore: false, truncated: false,
      lines: ['       MOVE 1 TO A.', '       GOBACK.'], outline: [],
    }),
  });
};

const drawer = document.getElementById('zl-code-drawer');
const badges = drawer.querySelector('[data-role="badges"]');
const viewport = drawer.querySelector('[data-role="viewport"]');
const findInput = drawer.querySelector('[data-role="find-input"]');
const findStat = drawer.querySelector('[data-role="find-stat"]');
const refreshListeners = windowListeners.get('zl-refresh') || [];

(async () => {
  // 1. Open STALE_ERR, then immediately switch to BIG.cbl at line 4200
  window.ZL_OPEN_CODE('cbl/STALE_ERR.cbl');
  const clearedMidLoad = window.ZL_CODE_VIEWER._internal.getState().lines.length === 0;
  window.ZL_OPEN_CODE('cbl/BIG.cbl', { line: 4200 });
  // Trigger stale rejection from first request -> must be ignored!
  if (rejectStaleFirst) rejectStaleFirst();
  await new Promise((r) => setTimeout(r, 20));

  const stateAfterBig = window.ZL_CODE_VIEWER._internal.getState();
  const usedLineParam = calls.some((c) => c.url.includes('path=cbl%2FBIG.cbl') && c.url.includes('line=4200') && !c.url.includes('start='));
  const hasOutsideMapBadge = badges.innerHTML.includes('Outside map');

  // 2. zl-refresh 'running' must NOT refetch; 'idle' sends If-None-Match & 304 is a no-op
  const callsBeforeRunning = calls.length;
  refreshListeners.forEach((fn) => fn({ detail: { state: 'running' } }));
  const callsAfterRunning = calls.length;

  viewport.scrollTop = 240;
  reloadMode = '304';
  refreshListeners.forEach((fn) => fn({ detail: { state: 'idle' } }));
  await new Promise((r) => setTimeout(r, 20));
  const sentIfNoneMatch = calls[calls.length - 1].headers['If-None-Match'];
  const etagAfter304 = window.ZL_CODE_VIEWER._internal.getState().etag;

  // 3. zl-refresh 'idle' with 200 reloads in place & preserves scrollTop + toasts
  reloadMode = '200';
  refreshListeners.forEach((fn) => fn({ detail: { state: 'idle' } }));
  await new Promise((r) => setTimeout(r, 20));
  const stateAfter200 = window.ZL_CODE_VIEWER._internal.getState();
  const scrollPreserved = viewport.scrollTop === 240;
  const reloadedToast = toasts.some((t) => t.includes('Reloaded BIG'));

  // 4. Live truncated file Find uses /api/source/search and jumps across windows on stepFind
  window.ZL_CODE_VIEWER.handleKeydown({
    key: 'f', ctrlKey: true, metaKey: false, altKey: false, shiftKey: false,
    preventDefault() {}, stopPropagation() {}, stopImmediatePropagation() {},
  });
  findInput.value = 'TOTAL';
  (findInput._listeners.get('input') || []).forEach((fn) => fn({}));
  await new Promise((r) => setTimeout(r, 100));
  const statRemote = findStat.textContent;
  // Step to match #2 on line 9500 -> triggers ?line=9500 fetch
  (findInput._listeners.get('keydown') || []).forEach((fn) => fn({ key: 'Enter', shiftKey: false, preventDefault() {} }));
  await new Promise((r) => setTimeout(r, 30));
  const jumpedTo9500 = window.ZL_CODE_VIEWER._internal.getState().startLine === 9498;

  // 5. Download button hits ?format=raw
  const dlBtn = drawer.querySelector('[data-act="download"]');
  (drawer._listeners.get('click') || []).forEach((fn) => fn({
    target: { closest: (sel) => (sel === '[data-act]' ? dlBtn : null) },
  }));
  await new Promise((r) => setTimeout(r, 20));
  const downloadedRaw = calls.some((c) => c.url.includes('format=raw'));

  // 6. Reload 404 renders File not found on disk
  reloadMode = '404';
  refreshListeners.forEach((fn) => fn({ detail: { state: 'idle' } }));
  await new Promise((r) => setTimeout(r, 20));
  const notFoundRendered = viewport.innerHTML.includes('File not found on disk');

  console.log(JSON.stringify({
    clearedMidLoad,
    usedLineParam,
    hasOutsideMapBadge,
    staleErrorIgnored: stateAfterBig.error === null && stateAfterBig.path === 'cbl/BIG.cbl',
    runningSkipped: callsAfterRunning === callsBeforeRunning,
    sentIfNoneMatch,
    etagAfter304,
    etagAfter200: stateAfter200.etag,
    updatedLineAfter200: stateAfter200.lines[1],
    scrollPreserved,
    reloadedToast,
    statRemote,
    jumpedTo9500,
    downloadedRaw,
    notFoundRendered,
  }));
})();
"""
    )
    out = _node_run(script)
    assert out["clearedMidLoad"] is True
    assert out["usedLineParam"] is True
    assert out["hasOutsideMapBadge"] is True
    assert out["staleErrorIgnored"] is True
    assert out["runningSkipped"] is True
    assert out["sentIfNoneMatch"] == 'W/"10-99"'
    assert out["etagAfter304"] == 'W/"10-99"'
    assert out["etagAfter200"] == 'W/"11-101"'
    assert "UPDATED" in str(out["updatedLineAfter200"])
    assert out["scrollPreserved"] is True
    assert out["reloadedToast"] is True
    assert out["statRemote"] == "1 / 2+"
    assert out["jumpedTo9500"] is True
    assert out["downloadedRaw"] is True
    assert out["notFoundRendered"] is True


def test_code_viewer_regex_find_inplace_stepping_and_mutual_exclusion() -> None:
    """Regex find handles valid/invalid/zero-length patterns, in-place .is-cur stepping avoids viewport rebuild, and Find/Goto are mutually exclusive."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
window.ZL_OPEN_CODE('f:cpy/ORDREC.cpy', {
  embeddedText: '       01  ORD-REC.\n           05  ORD-100 PIC 9(5).\n           05  ORD-200 PIC X(20).',
  embeddedLine: 10,
});

const drawer = document.getElementById('zl-code-drawer');
const findBar = drawer.querySelector('[data-role="find-bar"]');
const findInput = drawer.querySelector('[data-role="find-input"]');
const findStat = drawer.querySelector('[data-role="find-stat"]');
const gotoBar = drawer.querySelector('[data-role="goto-bar"]');
const regexBtn = drawer.querySelector('[data-act="find-regex"]');
const viewport = drawer.querySelector('[data-role="viewport"]');

const mkKey = (key, extra = {}) => ({
  key, ctrlKey: false, metaKey: false, altKey: false, shiftKey: false,
  preventDefault() {}, stopPropagation() {}, stopImmediatePropagation() {},
  ...extra,
});

// Open Find -> toggle regex -> match ORD-\d+ (2 matches)
window.ZL_CODE_VIEWER.handleKeydown(mkKey('f', { ctrlKey: true }));
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (sel) => (sel === '[data-act]' ? regexBtn : null) },
}));
findInput.value = 'ORD-\\d+';
(findInput._listeners.get('input') || []).forEach((fn) => fn({}));

setTimeout(() => {
  const regexStat = findStat.textContent;

  // Instrument viewport to verify in-place stepping toggles .is-cur WITHOUT rewriting viewport.innerHTML
  const mark1 = makeEl('mark');
  mark1.classList.add('zl-cv-mark', 'is-cur');
  const mark2 = makeEl('mark');
  mark2.classList.add('zl-cv-mark');
  const row11 = makeEl('div');
  row11.offsetTop = 20;
  row11.querySelectorAll = () => [mark1];
  const row12 = makeEl('div');
  row12.offsetTop = 40;
  row12.querySelectorAll = () => [mark2];

  let viewportRewrites = 0;
  const origInner = viewport.innerHTML;
  Object.defineProperty(viewport, 'innerHTML', {
    get() { return origInner; },
    set() { viewportRewrites += 1; },
    configurable: true,
  });
  viewport.querySelector = (sel) => {
    if (sel === '.zl-cv-row[data-line="11"]') return row11;
    if (sel === '.zl-cv-row[data-line="12"]') return row12;
    return null;
  };
  viewport.querySelectorAll = (sel) => (sel === 'mark.zl-cv-mark.is-cur' ? [mark1] : []);

  (findInput._listeners.get('keydown') || []).forEach((fn) => fn(mkKey('Enter')));
  const inPlaceWorked = viewportRewrites === 0 && !mark1.classList.contains('is-cur') && mark2.classList.contains('is-cur');

  // Restore viewport.innerHTML setter for remaining checks
  delete viewport.innerHTML;
  viewport.querySelector = () => null;
  viewport.querySelectorAll = () => [];

  // Zero-length regex guard (e.g. '^' must not hang)
  const zeroHtml = window.ZL_CODE_VIEWER._internal.applyFindMarks('<span>ABC</span>', 'ABC', '^', false, 0, true);

  // Invalid regex sets error state
  findInput.value = '[unclosed';
  (findInput._listeners.get('input') || []).forEach((fn) => fn({}));

  setTimeout(() => {
    const invalidStat = findStat.textContent;
    const inputInvalid = findInput.classList.contains('is-invalid');

    // Opening Go-to-line closes Find (mutually exclusive)
    window.ZL_CODE_VIEWER.handleKeydown(mkKey('g', { ctrlKey: true }));
    const gotoOpenedAndFindClosed = !gotoBar.hidden && findBar.hidden;

    // Opening Find closes Go-to-line
    window.ZL_CODE_VIEWER.handleKeydown(mkKey('f', { ctrlKey: true }));
    const findOpenedAndGotoClosed = !findBar.hidden && gotoBar.hidden;

    console.log(JSON.stringify({
      regexStat,
      inPlaceWorked,
      zeroHtml,
      invalidStat,
      inputInvalid,
      gotoOpenedAndFindClosed,
      findOpenedAndGotoClosed,
    }));
  }, 100);
}, 100);
"""
    )
    out = _node_run(script)
    assert out["regexStat"] == "1 / 2"
    assert out["inPlaceWorked"] is True
    assert out["zeroHtml"] == "<span>ABC</span>"
    assert out["invalidStat"] == "Invalid regex"
    assert out["inputInvalid"] is True
    assert out["gotoOpenedAndFindClosed"] is True
    assert out["findOpenedAndGotoClosed"] is True


def test_code_viewer_gutter_annotations_rules_copybooks_and_health() -> None:
    """Gutter annotations index program rules, copybook rules, and active health findings while skipping dismissed issues."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
graph.rules['cbl/ORDMAIN.cbl'].rules.push(
  ['Tax calculation in copybook', 'calculation', 11, 'code', '2000-TAX', 'ORDREC']
);
graph.health = {
  issues: [
    {
      id: 'sec-key', severity: 'high', kind: 'secret', title: 'Hardcoded token',
      detail: 'Remove secret from source', locations: [{ file: 'cbl/ORDMAIN.cbl', line: 10 }],
    },
    {
      id: 'dismissed-one', severity: 'medium', kind: 'unused', title: 'Ignored warning',
      detail: 'Dismissed', locations: [{ file: 'cbl/ORDMAIN.cbl', line: 10 }],
    },
  ],
  dismissed: [{ id: 'dismissed-one', severity: 'medium' }],
};
window.ZL_CODE_VIEWER.clearCache();
const inn = window.ZL_CODE_VIEWER._internal;

const mainAnn = inn.buildLineAnnotations('cbl/ORDMAIN.cbl');
const cpyAnn = inn.buildLineAnnotations('cpy/ORDREC.cpy');

window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl', {
  embeddedText: '       MOVE 1 TO A.\n       MOVE 2 TO B.',
  embeddedLine: 10,
});
const drawer = document.getElementById('zl-code-drawer');
const badges = drawer.querySelector('[data-role="badges"]');
const viewport = drawer.querySelector('[data-role="viewport"]');
const annCard = drawer.querySelector('[data-role="ann-card"]');

// Click gutter annotation button on line 10 -> opens floating annotation card
const fakeAnnBtn = makeEl('button');
fakeAnnBtn.dataset.annLine = '10';
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (sel) => (sel === '[data-ann-line]' ? fakeAnnBtn : null) },
}));
const cardOpen = !annCard.hidden && annCard.innerHTML.includes('Hardcoded token');

// Escape closes annotation card while keeping drawer open
window.ZL_CODE_VIEWER.handleKeydown({
  key: 'Escape', ctrlKey: false, metaKey: false, altKey: false, shiftKey: false,
  preventDefault() {}, stopPropagation() {}, stopImmediatePropagation() {},
});
const cardClosedAfterEsc = annCard.hidden && window.ZL_CODE_VIEWER.isOpen();

console.log(JSON.stringify({
  mainRuleCount: mainAnn.ruleCount,
  mainIssueCount: mainAnn.issueCount,
  cpyRuleCount: cpyAnn.ruleCount,
  cpyRuleFromProg: cpyAnn.byLine.get(11)?.rules[0]?.fromProgram || '',
  hasRulePill: badges.innerHTML.includes('data-act="cycle-rule"'),
  hasIssuePill: badges.innerHTML.includes('data-act="cycle-issue"'),
  hasGutterBtn: viewport.innerHTML.includes('data-ann-line="10"'),
  cardOpen,
  cardClosedAfterEsc,
}));
"""
    )
    out = _node_run(script)
    assert out["mainRuleCount"] == 1
    assert out["mainIssueCount"] == 1
    assert out["cpyRuleCount"] == 1
    assert out["cpyRuleFromProg"] == "cbl/ORDMAIN.cbl"
    assert out["hasRulePill"] is True
    assert out["hasIssuePill"] is True
    assert out["hasGutterBtn"] is True
    assert out["cardOpen"] is True
    assert out["cardClosedAfterEsc"] is True


def test_code_viewer_relations_tabs_history_wrap_and_quick_switcher() -> None:
    """Relations tab covers all 7 groups, Alt+Z persists word wrap, Ctrl+P quick switches files, and xref pushes history at exact line."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
graph.links = [
  { a: 'jcl/ORDJOB.jcl'.replace(/^/, 'f:'), b: 'f:cbl/ORDMAIN.cbl', k: 'call', w: 1 },
  { a: 'f:cbl/ORDMAIN.cbl', b: 'f:cpy/ORDREC.cpy', k: 'import', w: 1 },
];
graph.screens = [{ name: 'Order Screen', file: 'bms/ORDMAP.bms', program: 'ORDMAIN', tags: ['BMS'] }];
graph.flows = [{ id: 'job.ORDJOB', title: 'Nightly Orders', about: 'jcl/ORDJOB.jcl', steps: [{ ref: 'f:cbl/ORDMAIN.cbl' }] }];
window.ZL_CODE_VIEWER.clearCache();

const inn = window.ZL_CODE_VIEWER._internal;
const relMain = inn.buildFileRelations('cbl/ORDMAIN.cbl');
const relCpy = inn.buildFileRelations('cpy/ORDREC.cpy');

window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl', {
  embeddedText: '       MOVE 1 TO A.\n       CALL \'ORDCALC\'.\n       GOBACK.',
  embeddedLine: 54,
});
const drawer = document.getElementById('zl-code-drawer');
const viewport = drawer.querySelector('[data-role="viewport"]');
const outlineList = drawer.querySelector('[data-role="outline-list"]');
const switcher = drawer.querySelector('[data-role="switcher"]');
const switcherInput = drawer.querySelector('[data-role="switcher-input"]');
const copyPathLbl = drawer.querySelector('[data-role="copy-path-lbl"]');

// Switch side pane open and to 'relations' tab
const outlineBtn = drawer.querySelector('[data-act="outline"]');
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (sel) => (sel === '[data-act]' ? outlineBtn : null) },
}));
const relTab = makeEl('button');
relTab.dataset.sideTab = 'relations';
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (sel) => (sel === '[data-side-tab]' ? relTab : null) },
}));
const relHtml = outlineList.innerHTML;

// Select lines 54..56 -> dynamic citation label "Copy ref L54–L56"
const ln54 = makeEl('button'); ln54.dataset.ln = '54';
const ln56 = makeEl('button'); ln56.dataset.ln = '56';
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  shiftKey: false, target: { closest: (sel) => (sel === '[data-ln]' ? ln54 : null) },
}));
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  shiftKey: true, target: { closest: (sel) => (sel === '[data-ln]' ? ln56 : null) },
}));
const dynamicCiteLbl = copyPathLbl.textContent;

// Toggle word-wrap with Alt+Z -> persisted in cv-wrap
const mkKey = (key, extra = {}) => ({
  key, ctrlKey: false, metaKey: false, altKey: false, shiftKey: false,
  preventDefault() {}, stopPropagation() {}, stopImmediatePropagation() {},
  ...extra,
});
window.ZL_CODE_VIEWER.handleKeydown(mkKey('z', { altKey: true }));
const wrapOn = storeMem.get('cv-wrap') === true;

// Click xref on line 55 -> pushes history preserving line 55 on ORDMAIN so Alt+Left returns to L55
const fakeRow55 = makeEl('div'); fakeRow55.dataset.line = '55';
const fakeXref = makeEl('button'); fakeXref.dataset.xrefPath = 'cbl/ORDCALC.cbl';
fakeXref.closest = (sel) => (sel === '.zl-cv-row' ? fakeRow55 : null);
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (sel) => (sel === '[data-xref-path]' ? fakeXref : null) },
}));
const jumpedToCalc = inn.getState().path === 'cbl/ORDCALC.cbl';
window.ZL_CODE_VIEWER.handleKeydown(mkKey('ArrowLeft', { altKey: true }));
const backState = inn.getState();

// Ctrl+P when focused in drawer opens Quick File Switcher; filter 'ORDPROC' & Enter opens it
document.activeElement = viewport;
window.ZL_CODE_VIEWER.handleKeydown(mkKey('p', { ctrlKey: true }));
const switcherOpened = !switcher.hidden;
switcherInput.value = 'ORDPROC';
(switcherInput._listeners.get('input') || []).forEach((fn) => fn({}));
(switcherInput._listeners.get('keydown') || []).forEach((fn) => fn(mkKey('Enter')));
const switchedPath = inn.getState().path;
const switcherClosed = switcher.hidden;

console.log(JSON.stringify({
  mainRelKeys: relMain.sections.map((s) => s.key),
  cpyRelKeys: relCpy.sections.map((s) => s.key),
  relHasLineChip: relHtml.includes('data-jump-line="55"'),
  relHasXrefLink: relHtml.includes('data-xref-path="cbl/ORDCALC.cbl"'),
  dynamicCiteLbl,
  wrapOn,
  jumpedToCalc,
  backPath: backState.path,
  backLine: backState.hlStart,
  switcherOpened,
  switchedPath,
  switcherClosed,
}));
"""
    )
    out = _node_run(script)
    assert out["mainRelKeys"] == [
        "calls",
        "calledBy",
        "copies",
        "data",
        "screens",
        "jobs",
    ]
    assert out["cpyRelKeys"] == ["includedBy"]
    assert out["relHasLineChip"] is True
    assert out["relHasXrefLink"] is True
    assert out["dynamicCiteLbl"] == "Copy ref L54–L56"
    assert out["wrapOn"] is True
    assert out["jumpedToCalc"] is True
    assert out["backPath"] == "cbl/ORDMAIN.cbl"
    assert out["backLine"] == 55
    assert out["switcherOpened"] is True
    assert out["switchedPath"] == "jcl/ORDPROC.proc"
    assert out["switcherClosed"] is True


def test_code_viewer_shell_layout_classes_overlay_sync_and_a11y_tabs() -> None:
    """Body layout classes, CSS vars, #zl-lin-overlay MutationObserver/syncOverlayLayer, and non-nested role=tab structure work cleanly."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
const drawer = document.getElementById('zl-code-drawer');
const tabsEl = drawer.querySelector('[data-role="tabs"]');

// Open two files so tab strip renders
window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl');
window.ZL_OPEN_CODE('cpy/ORDREC.cpy');

const rightOpen = document.body.classList.contains('zl-cv-open-right');
const curW = document.documentElement.style.getPropertyValue('--zl-cv-cur-w');
const ariaLabel = drawer.getAttribute('aria-label');

// A11y tab structure: role="presentation" wraps sibling button[role="tab"] and button.zl-cv-tab-x (no nested button inside role="tab")
const tabsHtml = tabsEl.innerHTML;
const hasPresentation = tabsHtml.includes('role="presentation"');
const hasTabBtn = tabsHtml.includes('<button type="button" class="zl-cv-tab-btn" role="tab"');
const noNestedCloseInsideTab = !/<button[^>]*role="tab"[^>]*>(?:(?!<\/button>)[\s\S])*?zl-cv-tab-x/.test(tabsHtml);

// Switch to dock-bottom
const botBtn = drawer.querySelector('[data-act="dock-bottom"]');
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (sel) => (sel === '[data-act]' ? botBtn : null) },
}));
const bottomOpen = document.body.classList.contains('zl-cv-open-bottom') && !document.body.classList.contains('zl-cv-open-right');
const curH = document.documentElement.style.getPropertyValue('--zl-cv-cur-h');
const curWCleared = document.documentElement.style.getPropertyValue('--zl-cv-cur-w') === '';

// Appending #zl-lin-overlay to body automatically raises drawer via MutationObserver
const overlay = document.createElement('div');
overlay.id = 'zl-lin-overlay';
document.body.appendChild(overlay);
const aboveOnAdd = drawer.classList.contains('zl-cv-above-overlay');

// Removing #zl-lin-overlay clears zl-cv-above-overlay
document.body.removeChild(overlay);
const aboveOnRemove = drawer.classList.contains('zl-cv-above-overlay');

// Explicit syncOverlayLayer() API works directly too
byId.set('zl-lin-overlay', overlay);
window.ZL_CODE_VIEWER.syncOverlayLayer();
const aboveOnManualSync = drawer.classList.contains('zl-cv-above-overlay');
byId.delete('zl-lin-overlay');
window.ZL_CODE_VIEWER.syncOverlayLayer();

// Closing clears body classes & CSS vars
window.ZL_CODE_VIEWER.close(false);
const clearedOnClose = !document.body.classList.contains('zl-cv-open-right')
  && !document.body.classList.contains('zl-cv-open-bottom')
  && document.documentElement.style.getPropertyValue('--zl-cv-cur-w') === ''
  && document.documentElement.style.getPropertyValue('--zl-cv-cur-h') === '';

console.log(JSON.stringify({
  rightOpen,
  curW,
  ariaLabel,
  hasPresentation,
  hasTabBtn,
  noNestedCloseInsideTab,
  bottomOpen,
  curH,
  curWCleared,
  aboveOnAdd,
  aboveOnRemove,
  aboveOnManualSync,
  clearedOnClose,
}));
"""
    )
    out = _node_run(script)
    assert out["rightOpen"] is True
    assert str(out["curW"]).endswith("px")
    assert out["ariaLabel"] == "Source code viewer: ORDREC"
    assert out["hasPresentation"] is True
    assert out["hasTabBtn"] is True
    assert out["noNestedCloseInsideTab"] is True
    assert out["bottomOpen"] is True
    assert str(out["curH"]).endswith("px")
    assert out["curWCleared"] is True
    assert out["aboveOnAdd"] is True
    assert out["aboveOnRemove"] is False
    assert out["aboveOnManualSync"] is True
    assert out["clearedOnClose"] is True


def test_code_viewer_map_panel_and_ask_sheet_hooks() -> None:
    """SC.on('panel') intercepts vscode:// links, linkifies .hc-w, adds Exports/Files involved source buttons, and hooks #ask-sheet refs."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
const inn = window.ZL_CODE_VIEWER._internal;

// 1. resolveEditorHref handles vscode://file/repo/...
const resolvedHref = inn.resolveEditorHref('vscode://file/repo/cbl/ORDMAIN.cbl:42');

// 2. Build mock #panel with vscode:// link, .hc-w health locations, Exports L42 row, Files involved row, and answerPanel ref chip
const vscodeA = makeEl('a');
vscodeA.setAttribute('href', 'vscode://file/repo/cbl/ORDMAIN.cbl:42');

const hcW = makeEl('div');
hcW.innerHTML = 'cbl/ORDMAIN.cbl:62<br>+2 more';

const exportRow = makeEl('a');
const rcEl = makeEl('span'); rcEl.textContent = 'function · L42';
const rnEl = makeEl('div'); rnEl.textContent = '1000-MAIN';
exportRow.querySelector = (s) => (s === '.rc' ? rcEl : s === '.rn' ? rnEl : null);
const exportH3 = makeEl('h3'); exportH3.textContent = 'Exports 1';
const exportSec = makeEl('div');
exportSec.querySelector = (s) => (s === 'h3' ? exportH3 : null);
exportSec.querySelectorAll = (s) => (s === '.row' ? [exportRow] : []);

const edgeRow = makeEl('a'); edgeRow.dataset.go = 'f:cbl/ORDCALC.cbl';
const edgeH3 = makeEl('h3'); edgeH3.textContent = 'Files involved 1';
const edgeSec = makeEl('div');
edgeSec.querySelector = (s) => (s === 'h3' ? edgeH3 : null);
edgeSec.querySelectorAll = (s) => (s === '.row[data-go]' ? [edgeRow] : []);

const ansChip = makeEl('span'); ansChip.dataset.ref = 'f:cpy/ORDREC.cpy';

const panelEl = makeEl('aside');
panelEl.id = 'panel';
panelEl.querySelectorAll = (sel) => {
  if (sel.includes('vscode://')) return [vscodeA];
  if (sel === '.hc-w') return [hcW];
  if (sel === '.sec') return [exportSec, edgeSec];
  if (sel.includes('[data-ref]')) return [ansChip];
  return [];
};

inn.enhancePanel(panelEl, { selected: 'f:cbl/ORDMAIN.cbl' });

// Click intercepted vscode:// link -> opens code viewer at cbl/ORDMAIN.cbl:42
let prevented = false;
(panelEl._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-cv-path]' ? vscodeA : null) },
  preventDefault() { prevented = true; },
  stopPropagation() {},
}));
const openedFromVscode = inn.getState();

// 3. #ask-sheet [data-ref="f:..."] gets inline source button
const sheetChip = makeEl('span'); sheetChip.dataset.ref = 'f:cbl/ORDCALC.cbl';
const askSheet = makeEl('div');
askSheet.querySelectorAll = (s) => (s === '[data-ref]' ? [sheetChip] : []);
inn.enhanceAskSheet(askSheet);

console.log(JSON.stringify({
  resolvedHref,
  vscodeHookedPath: vscodeA.dataset.cvPath,
  vscodeHookedLine: vscodeA.dataset.cvLine,
  prevented,
  openedPath: openedFromVscode.path,
  openedLine: openedFromVscode.hlStart,
  hcWLinkified: hcW.innerHTML.includes('data-cv-path="cbl/ORDMAIN.cbl"') && hcW.innerHTML.includes('data-cv-line="62"') && hcW.innerHTML.includes('+2 more'),
  exportBtnLine: exportRow.children[0]?.dataset?.cvLine || '',
  edgeBtnPath: edgeRow.children[0]?.dataset?.cvPath || '',
  ansChipPath: ansChip.dataset.cvPath || '',
  askSheetBtnPath: sheetChip.children[0]?.dataset?.cvPath || '',
}));
"""
    )
    out = _node_run(script)
    assert out["resolvedHref"] == {"path": "cbl/ORDMAIN.cbl", "line": 42}
    assert out["vscodeHookedPath"] == "cbl/ORDMAIN.cbl"
    assert out["vscodeHookedLine"] == "42"
    assert out["prevented"] is True
    assert out["openedPath"] == "cbl/ORDMAIN.cbl"
    assert out["openedLine"] == 42
    assert out["hcWLinkified"] is True
    assert out["exportBtnLine"] == "42"
    assert out["edgeBtnPath"] == "cbl/ORDCALC.cbl"
    assert out["ansChipPath"] == "cpy/ORDREC.cpy"
    assert out["askSheetBtnPath"] == "cbl/ORDCALC.cbl"


def test_code_viewer_live_reload_includes_appended_lines() -> None:
    """Reloading a non-truncated file requests up to start+4999 so newly appended lines are never cut off."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
window.FLOORPLAN_SERVER = { token: 'tok-xyz', source: true, graphSha: 'sha-1' };

const reqUrls = [];
let diskLines = Array.from({ length: 60 }, (_, i) => `       MOVE ${i + 1} TO WS-X.`);
let etag = 'W/"1-60"';

sandbox.fetch = (url) => {
  reqUrls.push(url);
  const mStart = url.match(/[?&]start=(\d+)/);
  const mEnd = url.match(/[?&]end=(\d+)/);
  const start = mStart ? parseInt(mStart[1], 10) : 1;
  const end = mEnd ? parseInt(mEnd[1], 10) : 5000;
  const slice = diskLines.slice(start - 1, end);
  const actualEnd = start + slice.length - 1;
  return Promise.resolve({
    ok: true,
    status: 200,
    json: () => Promise.resolve({
      path: 'cbl/ORDMAIN.cbl',
      name: 'ORDMAIN',
      language: 'COBOL',
      kind: 'program',
      inMap: true,
      etag,
      mtimeMs: 1000,
      totalLines: diskLines.length,
      startLine: start,
      endLine: actualEnd,
      hasMore: actualEnd < diskLines.length,
      truncated: actualEnd < diskLines.length,
      lines: slice,
      outline: [],
    }),
  });
};

const drawer = document.getElementById('zl-code-drawer');
const reloadBtn = drawer.querySelector('[data-act="reload"]');

(async () => {
  window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl');
  await new Promise((r) => setTimeout(r, 20));
  const before = window.ZL_CODE_VIEWER._internal.getState();

  // Append line 61 on disk and trigger manual Reload
  diskLines.push('       DISPLAY "APPENDED LINE 61".');
  etag = 'W/"2-61"';
  (drawer._listeners.get('click') || []).forEach((fn) => fn({
    target: { closest: (sel) => (sel === '[data-act]' ? reloadBtn : null) },
  }));
  await new Promise((r) => setTimeout(r, 20));
  const after = window.ZL_CODE_VIEWER._internal.getState();

  console.log(JSON.stringify({
    beforeCount: before.lines.length,
    reloadUrl: reqUrls[reqUrls.length - 1],
    afterCount: after.lines.length,
    afterEndLine: after.endLine,
    afterHasMore: after.hasMore,
    lastLine: after.lines[after.lines.length - 1],
  }));
})();
"""
    )
    out = _node_run(script)
    assert out["beforeCount"] == 60
    assert "end=5000" in str(out["reloadUrl"])
    assert out["afterCount"] == 61
    assert out["afterEndLine"] == 61
    assert out["afterHasMore"] is False
    assert "APPENDED LINE 61" in str(out["lastLine"])


def test_code_viewer_sequence_only_cobol_lines() -> None:
    """Fixed-format COBOL lines of length <= 6 render as zl-cv-seq instead of yellow numeric tokens."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
const api = window.ZL_CODE_VIEWER;
const inn = api._internal;

const seqOnly6 = inn.highlightLine('007800', 'COBOL', 'cbl/ORDMAIN.cbl', true);
const seqPadded = inn.highlightLine('  0078', 'COBOL', 'cbl/ORDMAIN.cbl', true);
const seqSpaces = inn.highlightLine('      ', 'COBOL', 'cbl/ORDMAIN.cbl', true);
const freeShort = inn.highlightLine('007800', 'COBOL', 'cbl/ORDMAIN.cbl', false);

const multiFixed = api.highlightText(
  [
    '000100 IDENTIFICATION DIVISION.',
    '000200',
    '000300 PROCEDURE DIVISION.',
    '007800',
    '007900     MOVE 1 TO WS-A.',
  ].join('\n'),
  'COBOL'
);

console.log(JSON.stringify({
  seqOnly6,
  seqPadded,
  seqSpaces,
  freeShort,
  multiFixedLines: multiFixed.split('\n'),
}));
"""
    )
    out = _node_run(script)
    assert out["seqOnly6"] == '<span class="zl-cv-seq">007800</span>'
    assert "zl-tok-number" not in str(out["seqOnly6"])
    assert out["seqPadded"] == '<span class="zl-cv-seq">  0078</span>'
    assert "zl-tok-number" not in str(out["seqPadded"])
    assert out["seqSpaces"] == '<span class="zl-cv-seq">      </span>'
    assert "zl-tok-number" in str(out["freeShort"])
    fixed_lines = out["multiFixedLines"]
    assert fixed_lines[1] == '<span class="zl-cv-seq">000200</span>'
    assert fixed_lines[3] == '<span class="zl-cv-seq">007800</span>'


def test_code_viewer_deep_link_hash_sync_restore_and_copy_link() -> None:
    """Hash deep-linking syncs code/line/end via replaceState without clobbering Stitch/Map params, restores on ready/hashchange, and supports Copy link."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
const replaceCalls = [];
const copied = [];
SC.copy = (txt) => { copied.push(txt); return Promise.resolve(true); };

window.location = {
  href: 'http://localhost:8765/#view=programs',
  origin: 'http://localhost:8765',
  pathname: '/',
  search: '',
  hash: '#view=programs',
};
window.history = {
  state: null,
  replaceState(_st, _title, url) {
    replaceCalls.push(String(url));
    const s = String(url);
    const idx = s.indexOf('#');
    window.location.hash = idx >= 0 ? s.slice(idx) : '';
    window.location.href = 'http://localhost:8765/' + window.location.hash;
  },
};

const drawer = document.getElementById('zl-code-drawer');
const copyLinkBtn = drawer.querySelector('[data-act="copy-link"]');

// 1. Open file at line 10 -> updates hash preserving view=programs
window.ZL_OPEN_CODE('cpy/ORDREC.cpy', { line: 10 });
const hashAfterOpen = window.location.hash;
const deepLinkAfterOpen = window.ZL_CODE_VIEWER.getDeepLink();

// 2. Select range L10..L11 -> updates hash with &line=10&end=11
const ln10 = makeEl('button'); ln10.dataset.ln = '10';
const ln11 = makeEl('button'); ln11.dataset.ln = '11';
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  shiftKey: false, target: { closest: (s) => (s === '[data-ln]' ? ln10 : null) },
}));
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  shiftKey: true, target: { closest: (s) => (s === '[data-ln]' ? ln11 : null) },
}));
const hashAfterSelect = window.location.hash;

// 3. Copy link button copies exact deep link
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-act]' ? copyLinkBtn : null) },
}));
const copiedLink = copied[copied.length - 1] || '';

// 4. Close removes code/line/end while preserving #view=programs
window.ZL_CODE_VIEWER.close(false);
const hashAfterClose = window.location.hash;

// 5. Map hash params (#v=1&s=f:...) are preserved too
window.location.hash = '#v=1&s=f%3Acbl%2FORDMAIN.cbl';
window.location.href = 'http://localhost:8765/' + window.location.hash;
window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl', { line: 42 });
const mapHashOpen = window.location.hash;
window.ZL_CODE_VIEWER.close(false);
const mapHashClose = window.location.hash;

// 6. Auto-open on SC 'ready' and on 'hashchange'
window.location.hash = '#view=domains&code=cpy/ORDREC.cpy&line=10&end=11';
window.location.href = 'http://localhost:8765/' + window.location.hash;
(scListeners.get('ready') || []).forEach((fn) => fn());
const stateAfterReady = window.ZL_CODE_VIEWER._internal.getState();

window.location.hash = '#view=domains&code=cbl/ORDCALC.cbl&line=5';
window.location.href = 'http://localhost:8765/' + window.location.hash;
(windowListeners.get('hashchange') || []).forEach((fn) => fn());
const stateAfterHashChange = window.ZL_CODE_VIEWER._internal.getState();

console.log(JSON.stringify({
  hasGetDeepLink: typeof window.ZL_CODE_VIEWER.getDeepLink === 'function',
  hashAfterOpen,
  deepLinkAfterOpen,
  hashAfterSelect,
  copiedLink,
  hashAfterClose,
  mapHashOpen,
  mapHashClose,
  readyPath: stateAfterReady.path,
  readyHlStart: stateAfterReady.hlStart,
  readyHlEnd: stateAfterReady.hlEnd,
  hashChangePath: stateAfterHashChange.path,
  hashChangeLine: stateAfterHashChange.hlStart,
  replaceCount: replaceCalls.length,
}));
"""
    )
    out = _node_run(script)
    assert out["hasGetDeepLink"] is True
    assert out["hashAfterOpen"] == "#view=programs&code=cpy/ORDREC.cpy&line=10"
    assert out["deepLinkAfterOpen"] == (
        "http://localhost:8765/#view=programs&code=cpy/ORDREC.cpy&line=10"
    )
    assert out["hashAfterSelect"] == "#view=programs&code=cpy/ORDREC.cpy&line=10&end=11"
    assert out["copiedLink"] == (
        "http://localhost:8765/#view=programs&code=cpy/ORDREC.cpy&line=10&end=11"
    )
    assert out["hashAfterClose"] == "#view=programs"
    assert "v=1" in str(out["mapHashOpen"])
    assert "code=cbl/ORDMAIN.cbl&line=42" in str(out["mapHashOpen"])
    assert "code=" not in str(out["mapHashClose"])
    assert "v=1" in str(out["mapHashClose"])
    assert out["readyPath"] == "cpy/ORDREC.cpy"
    assert out["readyHlStart"] == 10
    assert out["readyHlEnd"] == 11
    assert out["hashChangePath"] == "cbl/ORDCALC.cbl"
    assert out["hashChangeLine"] == 5
    assert int(out["replaceCount"]) >= 4


def test_code_viewer_font_zoom_and_virtualization_row_height() -> None:
    """A-/A+ controls clamp to 11..18px, persist cv-fs, update --zl-cv-fs/--zl-cv-lh, and drive virtualization heights."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
const drawer = document.getElementById('zl-code-drawer');
const viewport = drawer.querySelector('[data-role="viewport"]');
const incBtn = drawer.querySelector('[data-act="font-inc"]');
const decBtn = drawer.querySelector('[data-act="font-dec"]');
const inn = window.ZL_CODE_VIEWER._internal;

const initFs = drawer.style.getPropertyValue('--zl-cv-fs');
const initLh = drawer.style.getPropertyValue('--zl-cv-lh');

// Open a 700-line file (triggers virtualization path > 600 lines)
const bigLines = Array.from({ length: 700 }, (_, i) => `       MOVE ${i + 1} TO WS-X.`).join('\n');
window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl', { embeddedText: bigLines, embeddedLine: 1, line: 350 });

// Click A+ 3 times (13 -> 16px, lh = Math.round(16 * 1.54) = 25px)
for (let i = 0; i < 3; i++) {
  (drawer._listeners.get('click') || []).forEach((fn) => fn({
    target: { closest: (s) => (s === '[data-act]' ? incBtn : null) },
  }));
}
const fsAt16 = drawer.style.getPropertyValue('--zl-cv-fs');
const lhAt16 = drawer.style.getPropertyValue('--zl-cv-lh');
const stored16 = storeMem.get('cv-fs');

// Re-render at line 350 to verify spacer uses 25px row height (winStart=199 -> 199*25=4975px)
window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl', { embeddedText: bigLines, embeddedLine: 1, line: 350 });
const hasUpdatedSpacer = viewport.innerHTML.includes(`height:${199 * 25}px`);

// Clamp upper bound at 18px and lower bound at 11px
inn.setFontSize(25);
const maxFs = inn.getState().fontSize;
const maxLh = inn.getLineHeightPx();
inn.setFontSize(5);
const minFs = inn.getState().fontSize;
const minLh = inn.getLineHeightPx();

// Click A- at minimum stays clamped at 11px
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-act]' ? decBtn : null) },
}));
const clampedMin = storeMem.get('cv-fs');

console.log(JSON.stringify({
  initFs,
  initLh,
  fsAt16,
  lhAt16,
  stored16,
  hasUpdatedSpacer,
  maxFs,
  maxLh,
  minFs,
  minLh,
  clampedMin,
}));
"""
    )
    out = _node_run(script)
    assert out == {
        "initFs": "13px",
        "initLh": "20px",
        "fsAt16": "16px",
        "lhAt16": "25px",
        "stored16": 16,
        "hasUpdatedSpacer": True,
        "maxFs": 18,
        "maxLh": 28,
        "minFs": 11,
        "minLh": 17,
        "clampedMin": 11,
    }


def test_code_viewer_inline_copy_include_peek() -> None:
    """COPY/INCLUDE lines render Peek chips, expand inline cards with REPLACING notes, preserve scroll, and support offline excerpts."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
const inn = window.ZL_CODE_VIEWER._internal;
const drawer = document.getElementById('zl-code-drawer');
const viewport = drawer.querySelector('[data-role="viewport"]');

// 1. Pure detection across COBOL COPY, REPLACING, EXEC SQL INCLUDE, PL/I %INCLUDE
const detCopy = inn.detectIncludeOnLine("       COPY ORDREC REPLACING ==:T:== BY ==WS-==.", 'COBOL', 'cbl/ORDMAIN.cbl', true);
const detSql = inn.detectIncludeOnLine("       EXEC SQL INCLUDE ORDREC END-EXEC.", 'COBOL', 'cbl/ORDMAIN.cbl', true);
const detPli = inn.detectIncludeOnLine("  %INCLUDE ORDREC;", 'PL/I', 'pli/A.pli', false);

// 2. Offline mode peek uses embedded dataset excerpt for cpy/ORDREC.cpy and preserves scrollTop
window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl', {
  embeddedText: [
    '000100 WORKING-STORAGE SECTION.',
    '000200 COPY ORDREC REPLACING ==:T:== BY ==WS-==.',
    '000300 PROCEDURE DIVISION.',
  ].join('\n'),
  embeddedLine: 1,
});
const hasPeekBtn = viewport.innerHTML.includes('data-peek-line="2"');
viewport.scrollTop = 180;
const fakePeekBtn = makeEl('button');
fakePeekBtn.dataset.peekLine = '2';
fakePeekBtn.dataset.peekMember = 'ORDREC';
fakePeekBtn.dataset.peekPath = 'cpy/ORDREC.cpy';
fakePeekBtn.dataset.peekRep = '==:T:== BY ==WS-==.';
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-peek-line]' ? fakePeekBtn : null) },
}));
const scrollPreservedOffline = viewport.scrollTop === 180;
const offlinePeekHtml = viewport.innerHTML;

// Clicking Open in split inside peek opens cpy/ORDREC.cpy in split pane
const fakeSplitBtn = makeEl('button');
fakeSplitBtn.dataset.peekSplit = 'cpy/ORDREC.cpy';
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-peek-split]' ? fakeSplitBtn : null) },
}));
const splitPathFromPeek = inn.getState().split.path;

// Closing peek removes card
const fakeCloseBtn = makeEl('button');
fakeCloseBtn.dataset.peekClose = '2';
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-peek-close]' ? fakeCloseBtn : null) },
}));
const peekClosed = !viewport.innerHTML.includes('data-peek-for="2"');

// 3. Live mode peek fetches ?symbol=UNINDEXED&kind=copybook when not in G.files and caches it
window.FLOORPLAN_SERVER = { token: 'tok-1', source: true, graphSha: 'sha-1' };
const fetchUrls = [];
sandbox.fetch = (url) => {
  fetchUrls.push(url);
  if (url.includes('symbol=EXTCPY')) {
    return Promise.resolve({
      ok: true, status: 200,
      json: () => Promise.resolve({
        path: 'cpy/EXTCPY.cpy', name: 'EXTCPY', language: 'COBOL', kind: 'copybook',
        totalLines: 2, startLine: 1, endLine: 2, hasMore: false, truncated: false,
        lines: ['       01 EXT-REC.', '          05 EXT-AMT PIC 9(7).'],
      }),
    });
  }
  return Promise.resolve({
    ok: true, status: 200,
    json: () => Promise.resolve({
      path: 'cbl/ORDMAIN.cbl', name: 'ORDMAIN', language: 'COBOL', kind: 'program',
      totalLines: 2, startLine: 1, endLine: 2, hasMore: false, truncated: false,
      lines: ['000100 WORKING-STORAGE SECTION.', '000200 COPY EXTCPY.'],
      outline: [],
    }),
  });
};

(async () => {
  window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl');
  await new Promise((r) => setTimeout(r, 20));
  inn.togglePeek(2, 'EXTCPY', '', false, '');
  await new Promise((r) => setTimeout(r, 20));
  const livePeekHtml = viewport.innerHTML;
  const symbolFetchCount = fetchUrls.filter((u) => u.includes('symbol=EXTCPY&kind=copybook')).length;
  // Toggle off and back on -> served from LRU cache (no extra network fetch)
  inn.togglePeek(2, 'EXTCPY', '', false, '');
  inn.togglePeek(2, 'EXTCPY', '', false, '');
  const symbolFetchCountAfterCache = fetchUrls.filter((u) => u.includes('symbol=EXTCPY&kind=copybook')).length;

  console.log(JSON.stringify({
    detCopy,
    detSqlMember: detSql && detSql.member,
    detPliMember: detPli && detPli.member,
    hasPeekBtn,
    scrollPreservedOffline,
    hasReplacingBadge: offlinePeekHtml.includes('REPLACING:'),
    hasOfflineCopybookCode: offlinePeekHtml.includes('ORD-REC'),
    hasOpenFullBtn: offlinePeekHtml.includes('data-peek-open="cpy/ORDREC.cpy"'),
    splitPathFromPeek,
    peekClosed,
    livePeekHasExtAmt: livePeekHtml.includes('EXT-AMT'),
    symbolFetchCount,
    symbolFetchCountAfterCache,
  }));
})();
"""
    )
    out = _node_run(script)
    assert out["detCopy"]["member"] == "ORDREC"
    assert out["detCopy"]["hasReplacing"] is True
    assert out["detSqlMember"] == "ORDREC"
    assert out["detPliMember"] == "ORDREC"
    assert out["hasPeekBtn"] is True
    assert out["scrollPreservedOffline"] is True
    assert out["hasReplacingBadge"] is True
    assert out["hasOfflineCopybookCode"] is True
    assert out["hasOpenFullBtn"] is True
    assert out["splitPathFromPeek"] == "cpy/ORDREC.cpy"
    assert out["peekClosed"] is True
    assert out["livePeekHasExtAmt"] is True
    assert out["symbolFetchCount"] == 1
    assert out["symbolFetchCountAfterCache"] == 1


def test_code_viewer_dual_pane_split_view() -> None:
    """Alt+S opens split picker prioritizing Copybooks/Screens/Callees/Jobs, opens secondary file, swaps panes, and closes cleanly."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
graph.files.push({ p: 'bms/ORDMAP.bms', name: 'ORDMAP', l: 'definition', kind: 'bms', loc: 20 });
graph.screens = [{ name: 'Order Screen', file: 'bms/ORDMAP.bms', program: 'ORDMAIN', tags: ['BMS'] }];
graph.flows = [{ id: 'job.ORDJOB', title: 'ORDJOB', about: 'jcl/ORDJOB.jcl', steps: [{ ref: 'f:cbl/ORDMAIN.cbl' }] }];
window.ZL_CODE_VIEWER.clearCache();

const drawer = document.getElementById('zl-code-drawer');
const splitPane = drawer.querySelector('[data-role="split-pane"]');
const splitPicker = drawer.querySelector('[data-role="split-picker"]');
const splitPickerList = drawer.querySelector('[data-role="split-picker-list"]');
const splitViewport = drawer.querySelector('[data-role="split-viewport"]');
const inn = window.ZL_CODE_VIEWER._internal;

window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl', {
  embeddedText: '       MOVE 1 TO WS-A.\n       GOBACK.',
  embeddedLine: 1,
});

// Press Alt+S -> opens split pane & picker
const consumedAltS = window.ZL_CODE_VIEWER.handleKeydown({
  key: 's', ctrlKey: false, metaKey: false, altKey: true, shiftKey: false,
  preventDefault() {}, stopPropagation() {}, stopImmediatePropagation() {},
});
const splitOpen = !splitPane.hidden && drawer.classList.contains('has-split');
const pickerOpen = !splitPicker.hidden;
const suggestions = inn.buildSplitSuggestions('');
const firstFourTags = suggestions.slice(0, 4).map((x) => x.tag);

// Pick cpy/ORDREC.cpy from split picker -> renders offline embedded excerpt in secondary pane
const pickBtn = makeEl('button');
pickBtn.dataset.splitPickPath = 'cpy/ORDREC.cpy';
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-split-pick-path]' ? pickBtn : null) },
}));
const splitLoadedHtml = splitViewport.innerHTML;
const splitPath = inn.getState().split.path;

// Swap split pane with primary pane
const swapBtn = drawer.querySelector('[data-act="split-swap"]');
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-act]' ? swapBtn : null) },
}));
const afterSwapPrimary = inn.getState().path;
const afterSwapSplit = inn.getState().split.path;

// Close split pane
const closeBtn = drawer.querySelector('[data-act="split-close"]');
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-act]' ? closeBtn : null) },
}));
const splitClosed = splitPane.hidden && !drawer.classList.contains('has-split');

console.log(JSON.stringify({
  consumedAltS,
  splitOpen,
  pickerOpen,
  pickerHasSuggestions: splitPickerList.innerHTML.includes('data-split-pick-path="cpy/ORDREC.cpy"'),
  firstFourTags,
  splitPath,
  splitHasCode: splitLoadedHtml.includes('ORD-REC'),
  afterSwapPrimary,
  afterSwapSplit,
  splitClosed,
}));
"""
    )
    out = _node_run(script)
    assert out["consumedAltS"] is True
    assert out["splitOpen"] is True
    assert out["pickerOpen"] is True
    assert out["pickerHasSuggestions"] is True
    assert out["firstFourTags"] == ["Copybook", "Screen", "Callee", "JCL Job"]
    assert out["splitPath"] == "cpy/ORDREC.cpy"
    assert out["splitHasCode"] is True
    assert out["afterSwapPrimary"] == "cpy/ORDREC.cpy"
    assert out["afterSwapSplit"] == "cbl/ORDMAIN.cbl"
    assert out["splitClosed"] is True


def test_code_viewer_paragraph_callers_and_complexity_lenses() -> None:
    """Paragraph lenses show callers & complexity from analysis.paragraphs (and G.code fallback), and popover jumps to PERFORM sites."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
window.FLOORPLAN_SERVER = { token: 'tok-1', source: true, graphSha: 'sha-1' };
sandbox.fetch = () => Promise.resolve({
  ok: true, status: 200,
  json: () => Promise.resolve({
    path: 'cbl/ORDMAIN.cbl', name: 'ORDMAIN', language: 'COBOL', kind: 'program',
    totalLines: 75, startLine: 1, endLine: 75, hasMore: false, truncated: false,
    lines: Array.from({ length: 75 }, (_, i) => {
      if (i === 9) return '001000 1000-MAIN.';
      if (i === 19) return '002000 2000-PROCESS-ORDERS.';
      if (i === 39) return '004000 3000-CALC-TAX.';
      if (i === 66) return '006700     PERFORM 3000-CALC-TAX.';
      return `00${String(i + 1).padStart(4, '0')}     CONTINUE.`;
    }),
    outline: [
      { name: '1000-MAIN', kind: 'paragraph', line: 10 },
      { name: '2000-PROCESS-ORDERS', kind: 'paragraph', line: 20 },
      { name: '3000-CALC-TAX', kind: 'paragraph', line: 40 },
    ],
    analysis: {
      paragraphs: [
        { name: '1000-MAIN', line: 10, complexity: 3, performedBy: [] },
        {
          name: '3000-CALC-TAX', line: 40, complexity: 6,
          performedBy: [
            { name: '2000-PROCESS-ORDERS', line: 67 },
            { name: '1000-MAIN', line: 15 },
          ],
        },
      ],
      assigns: [],
    },
  }),
});

const drawer = document.getElementById('zl-code-drawer');
const viewport = drawer.querySelector('[data-role="viewport"]');
const popover = drawer.querySelector('[data-role="popover"]');

(async () => {
  window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl');
  await new Promise((r) => setTimeout(r, 20));
  const html = viewport.innerHTML;

  // Click '2 callers · cx 6' pill on line 40 -> opens anchored popover listing PERFORM sites
  const lensBtn = makeEl('button');
  lensBtn.dataset.paraLens = '40';
  (drawer._listeners.get('click') || []).forEach((fn) => fn({
    target: { closest: (s) => (s === '[data-para-lens]' ? lensBtn : null) },
  }));
  const popOpen = !popover.hidden;
  const popHtml = popover.innerHTML;

  // Click caller 2000-PROCESS-ORDERS · L67 -> jumps to line 67 and closes popover
  const callerBtn = makeEl('button');
  callerBtn.dataset.popJumpLine = '67';
  (drawer._listeners.get('click') || []).forEach((fn) => fn({
    target: { closest: (s) => (s === '[data-pop-jump-line]' ? callerBtn : null) },
  }));
  const jumpedLine = window.ZL_CODE_VIEWER._internal.getState().hlStart;
  const popClosedAfterJump = popover.hidden;

  console.log(JSON.stringify({
    hasZeroCallersLens: html.includes('0 callers · cx 3'),
    hasTwoCallersLens: html.includes('2 callers · cx 6'),
    popOpen,
    popHasCaller: popHtml.includes('2000-PROCESS-ORDERS') && popHtml.includes('L67'),
    jumpedLine,
    popClosedAfterJump,
  }));
})();
"""
    )
    out = _node_run(script)
    assert out == {
        "hasZeroCallersLens": True,
        "hasTwoCallersLens": True,
        "popOpen": True,
        "popHasCaller": True,
        "jumpedLine": 67,
        "popClosedAfterJump": True,
    }


def test_code_viewer_bidirectional_jcl_dd_and_cobol_assign_bindings() -> None:
    """JCL DD lines jump to COBOL ASSIGN TO lines, and COBOL ASSIGN TO lines jump to single or multi-job JCL DD lines."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
graph.files.push(
  { p: 'jcl/NIGHTORD.jcl', name: 'NIGHTORD', l: 'JCL', kind: 'job', loc: 30 },
  { p: 'jcl/WEEKORD.jcl', name: 'WEEKORD', l: 'JCL', kind: 'job', loc: 30 },
);
graph.links = [
  { a: 'f:jcl/NIGHTORD.jcl', b: 'f:cbl/ORDMAIN.cbl', k: 'call', w: 1 },
  { a: 'f:jcl/WEEKORD.jcl', b: 'f:cbl/ORDMAIN.cbl', k: 'call', w: 1 },
];
graph.crud = {
  members: [
    { ref: 'f:jcl/NIGHTORD.jcl', name: 'NIGHTORD', kind: 'job' },
    { ref: 'f:jcl/WEEKORD.jcl', name: 'WEEKORD', kind: 'job' },
  ],
  stores: [
    { name: 'PROD.ORDERS', kind: 'dataset' },
    { name: 'PROD.AUDIT', kind: 'dataset' },
  ],
  disp: [
    [0, 0, [['STEP010', 'ORDMAST', 'SHR', 'SHR,KEEP,KEEP', 12]]],
    [1, 0, [['STEP020', 'ORDMAST', 'OLD', 'OLD,KEEP,KEEP', 18]]],
    [0, 1, [['STEP010', 'ORDAUD', 'MOD', 'MOD,CATLG,DELETE', 13]]],
  ],
};
window.ZL_CODE_VIEWER.clearCache();

window.FLOORPLAN_SERVER = { token: 'tok-1', source: true, graphSha: 'sha-1' };
sandbox.fetch = (url) => {
  if (url.includes('NIGHTORD.jcl')) {
    return Promise.resolve({
      ok: true, status: 200,
      json: () => Promise.resolve({
        path: 'jcl/NIGHTORD.jcl', name: 'NIGHTORD', language: 'JCL', kind: 'job',
        totalLines: 14, startLine: 1, endLine: 14, hasMore: false, truncated: false,
        lines: [
          '//NIGHTORD JOB (ACCT),CLASS=A',
          '//STEP010  EXEC PGM=ORDMAIN',
          ...Array.from({ length: 9 }, () => '//* spacer'),
          '//ORDMAST  DD DSN=PROD.ORDERS,DISP=SHR',
          '//ORDAUD   DD DSN=PROD.AUDIT,DISP=MOD',
          '//',
        ],
        outline: [],
        analysis: {
          dds: [
            { step: 'STEP010', pgm: 'ORDMAIN', dd: 'ORDMAST', dsn: 'PROD.ORDERS', line: 12 },
            { step: 'STEP010', pgm: 'ORDMAIN', dd: 'ORDAUD', dsn: 'PROD.AUDIT', line: 13 },
          ],
        },
      }),
    });
  }
  if (url.includes('WEEKORD.jcl')) {
    return Promise.resolve({
      ok: true, status: 200,
      json: () => Promise.resolve({
        path: 'jcl/WEEKORD.jcl', name: 'WEEKORD', language: 'JCL', kind: 'job',
        totalLines: 20, startLine: 1, endLine: 20, hasMore: false, truncated: false,
        lines: Array.from({ length: 20 }, (_, i) => (i === 17 ? '//ORDMAST  DD DSN=PROD.ORDERS,DISP=OLD' : '//* line')),
        outline: [],
        analysis: { dds: [{ step: 'STEP020', pgm: 'ORDMAIN', dd: 'ORDMAST', dsn: 'PROD.ORDERS', line: 18 }] },
      }),
    });
  }
  return Promise.resolve({
    ok: true, status: 200,
    json: () => Promise.resolve({
      path: 'cbl/ORDMAIN.cbl', name: 'ORDMAIN', language: 'COBOL', kind: 'program',
      totalLines: 12, startLine: 1, endLine: 12, hasMore: false, truncated: false,
      lines: [
        '000100 IDENTIFICATION DIVISION.',
        '000200* ORDMAST COMMENT LINE',
        '000300 ENVIRONMENT DIVISION.',
        '000400 INPUT-OUTPUT SECTION.',
        '000500 FILE-CONTROL.',
        '000600     SELECT ORD-FILE ASSIGN TO UT-S-ORDMAST.',
        '000700     SELECT AUD-FILE ASSIGN TO ORDAUD.',
        '000800 PROCEDURE DIVISION.',
      ],
      outline: [],
      analysis: {
        paragraphs: [],
        assigns: [
          { dd: 'ORDMAST', fileName: 'ORD-FILE', line: 6 },
          { dd: 'ORDAUD', fileName: 'AUD-FILE', line: 7 },
        ],
      },
    }),
  });
};

const drawer = document.getElementById('zl-code-drawer');
const viewport = drawer.querySelector('[data-role="viewport"]');
const popover = drawer.querySelector('[data-role="popover"]');

(async () => {
  // 1. Open JCL file -> renders → ORDMAIN · ASSIGN TO ORDMAST chip
  window.ZL_OPEN_CODE('jcl/NIGHTORD.jcl');
  await new Promise((r) => setTimeout(r, 20));
  const jclHtml = viewport.innerHTML;

  // Click JCL->COBOL binding chip -> jumps to ORDMAIN at exact ASSIGN TO line (L6, not comment L2!)
  const bindBtn = makeEl('button');
  bindBtn.dataset.bindTarget = 'cbl/ORDMAIN.cbl';
  bindBtn.dataset.bindDd = 'ORDMAST';
  bindBtn.dataset.bindCtx = 'ASSIGN TO ORDMAST';
  (drawer._listeners.get('click') || []).forEach((fn) => fn({
    target: { closest: (s) => (s === '[data-bind-target]' ? bindBtn : null) },
  }));
  await new Promise((r) => setTimeout(r, 20));
  const cobolState = window.ZL_CODE_VIEWER._internal.getState();
  const cobolHtml = viewport.innerHTML;

  // 2. Click multi-binding chip on L6 (ORDMAST bound by NIGHTORD + WEEKORD) -> opens popover
  const multiBtn = makeEl('button');
  multiBtn.dataset.cobolBindLine = '6';
  (drawer._listeners.get('click') || []).forEach((fn) => fn({
    target: { closest: (s) => (s === '[data-cobol-bind-line]' ? multiBtn : null) },
  }));
  const multiPopOpen = !popover.hidden;
  const multiPopHtml = popover.innerHTML;

  // Click WEEKORD.STEP020 in popover -> opens WEEKORD.jcl at L18
  const popOpenBtn = makeEl('button');
  popOpenBtn.dataset.popOpenPath = 'jcl/WEEKORD.jcl';
  popOpenBtn.dataset.popOpenLine = '18';
  popOpenBtn.dataset.popOpenDd = 'ORDMAST';
  (drawer._listeners.get('click') || []).forEach((fn) => fn({
    target: { closest: (s) => (s === '[data-pop-open-path]' ? popOpenBtn : null) },
  }));
  await new Promise((r) => setTimeout(r, 20));
  const weekState = window.ZL_CODE_VIEWER._internal.getState();

  // 3. Re-open ORDMAIN and click single-binding chip on L7 (ORDAUD -> NIGHTORD.STEP010 L13 directly)
  window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl');
  await new Promise((r) => setTimeout(r, 20));
  const singleBtn = makeEl('button');
  singleBtn.dataset.cobolBindLine = '7';
  (drawer._listeners.get('click') || []).forEach((fn) => fn({
    target: { closest: (s) => (s === '[data-cobol-bind-line]' ? singleBtn : null) },
  }));
  await new Promise((r) => setTimeout(r, 20));
  const nightState = window.ZL_CODE_VIEWER._internal.getState();

  console.log(JSON.stringify({
    jclHasChip: jclHtml.includes('→ ORDMAIN · ASSIGN TO ORDMAST'),
    cobolPath: cobolState.path,
    cobolAssignLine: cobolState.hlStart,
    cobolHasMultiChip: cobolHtml.includes('← NIGHTORD.STEP010 +1'),
    cobolHasSingleChip: cobolHtml.includes('← NIGHTORD.STEP010'),
    multiPopOpen,
    multiPopHasBothJobs: multiPopHtml.includes('NIGHTORD.STEP010') && multiPopHtml.includes('WEEKORD.STEP020'),
    weekPath: weekState.path,
    weekLine: weekState.hlStart,
    nightPath: nightState.path,
    nightLine: nightState.hlStart,
  }));
})();
"""
    )
    out = _node_run(script)
    assert out == {
        "jclHasChip": True,
        "cobolPath": "cbl/ORDMAIN.cbl",
        "cobolAssignLine": 6,
        "cobolHasMultiChip": True,
        "cobolHasSingleChip": True,
        "multiPopOpen": True,
        "multiPopHasBothJobs": True,
        "weekPath": "jcl/WEEKORD.jcl",
        "weekLine": 18,
        "nightPath": "jcl/NIGHTORD.jcl",
        "nightLine": 13,
    }


def test_code_viewer_git_diff_gutter_and_inline_removed_lines() -> None:
    """When FLOORPLAN_SERVER.sourceGit is true, git diff gutter bars and toggleable inline removed lines render cleanly."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
window.FLOORPLAN_SERVER = { token: 'tok-1', source: true, sourceGit: true, graphSha: 'sha-1' };
const gitCalls = [];
sandbox.fetch = (url) => {
  if (url.startsWith('/api/source/git?')) {
    gitCalls.push(url);
    return Promise.resolve({
      ok: true, status: 200,
      json: () => Promise.resolve({
        available: true,
        path: 'cbl/ORDMAIN.cbl',
        base: 'HEAD',
        status: 'modified',
        added: [2],
        modified: [3],
        deletedAfter: [4],
        hunks: [
          {
            oldStart: 2, oldCount: 1, newStart: 3, newCount: 1,
            oldLines: ['       MOVE OLD-VAL TO WS-A.'],
            newLines: ['       MOVE NEW-VAL TO WS-A.'],
          },
          {
            oldStart: 4, oldCount: 1, newStart: 4, newCount: 0,
            oldLines: ['       DISPLAY "REMOVED".'],
            newLines: [],
          },
        ],
      }),
    });
  }
  return Promise.resolve({
    ok: true, status: 200,
    json: () => Promise.resolve({
      path: 'cbl/ORDMAIN.cbl', name: 'ORDMAIN', language: 'COBOL', kind: 'program',
      totalLines: 5, startLine: 1, endLine: 5, hasMore: false, truncated: false,
      lines: [
        '       PROCEDURE DIVISION.',
        '       MOVE 1 TO WS-NEW.',
        '       MOVE NEW-VAL TO WS-A.',
        '       PERFORM 2000-END.',
        '       GOBACK.',
      ],
      outline: [],
    }),
  });
};

const drawer = document.getElementById('zl-code-drawer');
const badges = drawer.querySelector('[data-role="badges"]');
const viewport = drawer.querySelector('[data-role="viewport"]');

(async () => {
  window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl');
  await new Promise((r) => setTimeout(r, 30));

  const htmlCollapsed = viewport.innerHTML;
  const badgeHtml = badges.innerHTML;

  // Click header Diff toggle pill -> expands inline removed (-) lines
  viewport.scrollTop = 90;
  const diffBtn = makeEl('button');
  diffBtn.dataset.act = 'toggle-diff';
  (drawer._listeners.get('click') || []).forEach((fn) => fn({
    target: { closest: (s) => (s === '[data-act]' ? diffBtn : null) },
  }));
  const htmlExpanded = viewport.innerHTML;
  const scrollKept = viewport.scrollTop === 90;

  // Toggle again -> collapses removed lines
  (drawer._listeners.get('click') || []).forEach((fn) => fn({
    target: { closest: (s) => (s === '[data-act]' ? diffBtn : null) },
  }));
  const htmlRecollapsed = viewport.innerHTML;

  console.log(JSON.stringify({
    gitCallCount: gitCalls.length,
    hasAddedBar: htmlCollapsed.includes('is-git-added'),
    hasModifiedBar: htmlCollapsed.includes('is-git-modified'),
    hasDeletedAfterBar: htmlCollapsed.includes('is-git-deleted-after'),
    hasDiffPill: badgeHtml.includes('data-act="toggle-diff"') && badgeHtml.includes('+1 ~1 -2'),
    removedHiddenInitially: !htmlCollapsed.includes('MOVE OLD-VAL TO WS-A.'),
    removedShownWhenExpanded: htmlExpanded.includes('MOVE OLD-VAL TO WS-A.') && htmlExpanded.includes('DISPLAY &quot;REMOVED&quot;.') || htmlExpanded.includes('DISPLAY "REMOVED".'),
    scrollKept,
    removedHiddenAgain: !htmlRecollapsed.includes('MOVE OLD-VAL TO WS-A.'),
  }));
})();
"""
    )
    out = _node_run(script)
    assert out == {
        "gitCallCount": 1,
        "hasAddedBar": True,
        "hasModifiedBar": True,
        "hasDeletedAfterBar": True,
        "hasDiffPill": True,
        "removedHiddenInitially": True,
        "removedShownWhenExpanded": True,
        "scrollKept": True,
        "removedHiddenAgain": True,
    }


def test_code_viewer_ask_mock_search_repo_bridges_and_compact_mobile_footer() -> None:
    """Ask, Mock (header + inline boundary pills), Search repo (button + Ctrl+Shift+F), and compact mobile footer work cleanly."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
const askCalls = [];
const mockCalls = [];
const searchCalls = [];
window.ZL_ASK_CODE_SELECTION = (payload) => askCalls.push(payload);
window.ZL_OPEN_MOCK_FOR_PROGRAM = (path, opts) => mockCalls.push({ path, ...opts });
window.ZL_OPEN_CODE_SEARCH = (q, opts) => searchCalls.push({ q, hasTrigger: Boolean(opts && opts.triggerEl) });

window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl', {
  embeddedText: [
    '000100 PROCEDURE DIVISION.',
    '000200 1000-MAIN.',
    "000300     CALL 'ORDCALC' USING ORD-REC.",
    '000400     EXEC CICS LINK PROGRAM(\'ORDCALC\') END-EXEC.',
    '000500     EXEC SQL SELECT 1 INTO :WS-X FROM ORDERS END-EXEC.',
    '000600     GOBACK.',
  ].join('\n'),
  embeddedLine: 60,
  analysis: {
    paragraphs: [{ name: '1000-MAIN', line: 61, complexity: 2, performedBy: [] }],
    assigns: [],
  },
});

const drawer = document.getElementById('zl-code-drawer');
const viewport = drawer.querySelector('[data-role="viewport"]');
const askLbl = drawer.querySelector('[data-role="ask-lbl"]');
const askBtn = drawer.querySelector('[data-act="ask"]');
const mockBtn = drawer.querySelector('[data-act="mock-prog"]');
const searchBtn = drawer.querySelector('[data-act="search-repo"]');
const moreBtn = drawer.querySelector('[data-act="ftr-more"]');
const moreMenu = drawer.querySelector('[data-role="ftr-more-menu"]');

// 1. Select lines 62..64 -> Ask button shows "Ask L62–L64" and sends exact payload
const ln62 = makeEl('button'); ln62.dataset.ln = '62';
const ln64 = makeEl('button'); ln64.dataset.ln = '64';
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  shiftKey: false, target: { closest: (s) => (s === '[data-ln]' ? ln62 : null) },
}));
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  shiftKey: true, target: { closest: (s) => (s === '[data-ln]' ? ln64 : null) },
}));
const askBtnLabelSelected = askLbl.textContent;
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-act]' ? askBtn : null) },
}));

// 2. Header Mock button visible for COBOL program + inline Mock pills on CALL/CICS/SQL lines
const mockVisibleForProg = !mockBtn.hidden;
const vpHtml = viewport.innerHTML;
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-act]' ? mockBtn : null) },
}));
const inlineMockPill = makeEl('button');
inlineMockPill.dataset.mockLine = '62';
inlineMockPill.dataset.mockBoundary = 'CALL';
inlineMockPill.dataset.mockTarget = 'ORDCALC';
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-mock-line]' ? inlineMockPill : null) },
}));

// 3. Header Search repo button & Ctrl+Shift+F (does NOT collide with Ctrl+F)
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-act]' ? searchBtn : null) },
}));
const consumedCtrlShiftF = window.ZL_CODE_VIEWER.handleKeydown({
  key: 'F', ctrlKey: true, metaKey: false, altKey: false, shiftKey: true,
  preventDefault() {}, stopPropagation() {}, stopImmediatePropagation() {},
});

// 4. Mobile footer More menu toggle + compact CSS rules present
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-act]' ? moreBtn : null) },
}));
const moreMenuOpened = !moreMenu.hidden;
const styleText = head.children.map((c) => c.textContent || '').join('\n');

// 5. Mock button hidden when viewing a copybook
window.ZL_OPEN_CODE('cpy/ORDREC.cpy');
const mockHiddenForCopybook = mockBtn.hidden;

console.log(JSON.stringify({
  askBtnLabelSelected,
  askCall: askCalls[0],
  mockVisibleForProg,
  hasCallMockPill: vpHtml.includes('data-mock-boundary="CALL"') && vpHtml.includes('data-mock-target="ORDCALC"'),
  hasCicsMockPill: vpHtml.includes('data-mock-boundary="CICS"'),
  hasSqlMockPill: vpHtml.includes('data-mock-boundary="SQL"'),
  mockHeaderCall: mockCalls[0],
  mockInlineCall: mockCalls[1],
  searchCallCount: searchCalls.length,
  consumedCtrlShiftF,
  moreMenuOpened,
  hasCompactMobileFooterCss: styleText.includes('min-height: 36px') && styleText.includes('padding: 4px 8px') && styleText.includes('.zl-cv-lbl-short'),
  mockHiddenForCopybook,
}));
"""
    )
    out = _node_run(script)
    assert out["askBtnLabelSelected"] == "Ask L62–L64"
    assert out["askCall"]["path"] == "cbl/ORDMAIN.cbl"
    assert out["askCall"]["name"] == "ORDMAIN"
    assert out["askCall"]["startLine"] == 62
    assert out["askCall"]["endLine"] == 64
    assert out["askCall"]["paragraph"] == "1000-MAIN"
    assert "CALL 'ORDCALC'" in str(out["askCall"]["snippet"])
    assert out["mockVisibleForProg"] is True
    assert out["hasCallMockPill"] is True
    assert out["hasCicsMockPill"] is True
    assert out["hasSqlMockPill"] is True
    assert out["mockHeaderCall"]["path"] == "cbl/ORDMAIN.cbl"
    assert out["mockInlineCall"] == {
        "path": "cbl/ORDMAIN.cbl",
        "name": "ORDMAIN",
        "line": 62,
        "target": "ORDCALC",
        "boundary": "CALL",
    }
    assert out["searchCallCount"] == 2
    assert out["consumedCtrlShiftF"] is True
    assert out["moreMenuOpened"] is True
    assert out["hasCompactMobileFooterCss"] is True
    assert out["mockHiddenForCopybook"] is True


def test_code_viewer_peek_and_split_cache_isolation() -> None:
    """Peek (end=200&outline=0) and Split (end=2000&outline=0) never poison primary sourceCache."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
window.FLOORPLAN_SERVER = { token: 'tok-1', source: true, graphSha: 'sha-cache' };
const fetchedUrls = [];
sandbox.fetch = (url) => {
  fetchedUrls.push(url);
  if (url.includes('ORDREC.cpy')) {
    const isPeek = url.includes('end=200') && url.includes('outline=0');
    const isSplit = url.includes('end=2000') && url.includes('outline=0');
    if (isPeek) {
      return Promise.resolve({
        ok: true, status: 200,
        json: () => Promise.resolve({
          path: 'cpy/ORDREC.cpy', name: 'ORDREC', language: 'COBOL', kind: 'copybook',
          totalLines: 320, startLine: 1, endLine: 200, hasMore: true, truncated: true,
          lines: Array.from({ length: 200 }, (_, i) => `       05  F-${i + 1} PIC X.`),
          outline: [],
        }),
      });
    }
    if (isSplit) {
      return Promise.resolve({
        ok: true, status: 200,
        json: () => Promise.resolve({
          path: 'cpy/ORDREC.cpy', name: 'ORDREC', language: 'COBOL', kind: 'copybook',
          totalLines: 320, startLine: 1, endLine: 320, hasMore: false, truncated: false,
          lines: Array.from({ length: 320 }, (_, i) => `       05  F-${i + 1} PIC X.`),
          outline: [],
        }),
      });
    }
    return Promise.resolve({
      ok: true, status: 200,
      json: () => Promise.resolve({
        path: 'cpy/ORDREC.cpy', name: 'ORDREC', language: 'COBOL', kind: 'copybook',
        totalLines: 320, startLine: 1, endLine: 320, hasMore: false, truncated: false,
        lines: Array.from({ length: 320 }, (_, i) => `       05  F-${i + 1} PIC X.`),
        outline: [{ name: 'ORD-REC', kind: 'record', line: 1 }],
      }),
    });
  }
  if (url.includes('ORDCALC.cbl')) {
    const isOutlineOff = url.includes('outline=0');
    return Promise.resolve({
      ok: true, status: 200,
      json: () => Promise.resolve({
        path: 'cbl/ORDCALC.cbl', name: 'ORDCALC', language: 'COBOL', kind: 'program',
        totalLines: 2500, startLine: 1, endLine: isOutlineOff ? 2000 : 2500,
        hasMore: isOutlineOff, truncated: false,
        lines: Array.from({ length: isOutlineOff ? 2000 : 2500 }, (_, i) => `       MOVE ${i + 1} TO WS-X.`),
        outline: isOutlineOff ? [] : [{ name: '9000-CALC', kind: 'paragraph', line: 50 }],
      }),
    });
  }
  return Promise.resolve({
    ok: true, status: 200,
    json: () => Promise.resolve({
      path: 'cbl/ORDMAIN.cbl', name: 'ORDMAIN', language: 'COBOL', kind: 'program',
      totalLines: 5, startLine: 1, endLine: 5, hasMore: false, truncated: false,
      lines: [
        '       DATA DIVISION.',
        '       COPY ORDREC.',
        '       PROCEDURE DIVISION.',
        "       CALL 'ORDCALC'.",
        '       GOBACK.',
      ],
      outline: [{ name: '1000-MAIN', kind: 'paragraph', line: 3 }],
    }),
  });
};

(async () => {
  // 1. Open ORDMAIN, peek ORDREC (fetches end=200&outline=0 into peekCache)
  window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl');
  await new Promise((r) => setTimeout(r, 20));
  window.ZL_CODE_VIEWER._internal.togglePeek(2, 'ORDREC', 'cpy/ORDREC.cpy', false, '');
  await new Promise((r) => setTimeout(r, 20));

  // 2. Click "Open full file" -> must fetch full 320 lines with outline=1 (not cached 200-line peek!)
  window.ZL_OPEN_CODE('cpy/ORDREC.cpy');
  await new Promise((r) => setTimeout(r, 20));
  const afterFullOpen = window.ZL_CODE_VIEWER._internal.getState();

  // 3. Open ORDCALC in split view (fetches end=2000&outline=0 into splitCache)
  window.ZL_CODE_VIEWER.openSplit('cbl/ORDCALC.cbl');
  await new Promise((r) => setTimeout(r, 20));

  // 4. Swap with primary -> must fetch ORDCALC with outline=1 instead of reusing split's outline=0 payload
  window.ZL_CODE_VIEWER._internal.swapSplitWithPrimary();
  await new Promise((r) => setTimeout(r, 20));
  const afterSwap = window.ZL_CODE_VIEWER._internal.getState();

  console.log(JSON.stringify({
    fetchedUrls,
    fullOpenLineCount: afterFullOpen.lines.length,
    fullOpenOutlineNames: afterFullOpen.outline.map((s) => s.name),
    swapPrimaryPath: afterSwap.path,
    swapPrimaryLineCount: afterSwap.lines.length,
    swapPrimaryOutlineNames: afterSwap.outline.map((s) => s.name),
  }));
})();
"""
    )
    out = _node_run(script)
    urls = out["fetchedUrls"]
    assert isinstance(urls, list)
    assert any("ORDREC.cpy" in u and "end=200&outline=0" in u for u in urls)
    assert any("ORDREC.cpy" in u and "end=5000&outline=1" in u for u in urls)
    assert out["fullOpenLineCount"] == 320
    assert out["fullOpenOutlineNames"] == ["ORD-REC"]
    assert any("ORDCALC.cbl" in u and "outline=0" in u for u in urls)
    assert any("ORDCALC.cbl" in u and "outline=1" in u for u in urls)
    assert out["swapPrimaryPath"] == "cbl/ORDCALC.cbl"
    assert out["swapPrimaryLineCount"] == 2500
    assert out["swapPrimaryOutlineNames"] == ["9000-CALC"]


def test_code_viewer_yields_keydown_when_code_search_open() -> None:
    """handleKeydown yields immediately when #zl-code-search / ZL_CODE_SEARCH is open."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
window.ZL_OPEN_CODE('cpy/ORDREC.cpy', {
  embeddedText: '       01  ORD-REC.\n           05  ORD-ID PIC 9(5).',
  embeddedLine: 1,
});
const drawer = document.getElementById('zl-code-drawer');
// Put viewer in fullscreen (modal mode) so Tab focus-trap and Escape would normally intercept
const fsBtn = makeEl('button');
fsBtn.dataset.act = 'fullscreen';
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-act]' ? fsBtn : null) },
}));

let searchOpen = true;
window.ZL_CODE_SEARCH = { isOpen: () => searchOpen };

const mkEv = (key, extra = {}) => ({
  key,
  ctrlKey: false,
  metaKey: false,
  altKey: false,
  shiftKey: false,
  preventDefault() { this._prevented = true; },
  stopPropagation() { this._stopped = true; },
  stopImmediatePropagation() { this._imm = true; },
  ...extra,
});

const keys = [
  ['ctrlF', mkEv('f', { ctrlKey: true })],
  ['ctrlG', mkEv('g', { ctrlKey: true })],
  ['altS', mkEv('s', { altKey: true })],
  ['altZ', mkEv('z', { altKey: true })],
  ['altLeft', mkEv('ArrowLeft', { altKey: true })],
  ['esc', mkEv('Escape')],
  ['tab', mkEv('Tab')],
];

const resultsWhileSearchOpen = {};
for (const [name, ev] of keys) {
  resultsWhileSearchOpen[name] = window.ZL_CODE_VIEWER.handleKeydown(ev);
}
const viewerStillOpen = window.ZL_CODE_VIEWER.isOpen();
const findStillClosed = !window.ZL_CODE_VIEWER._internal.getState().findOpen;

// Once workspace code search closes, Ctrl+F works on code viewer again
searchOpen = false;
const ctrlFAfterClose = window.ZL_CODE_VIEWER.handleKeydown(mkEv('f', { ctrlKey: true }));
const findOpenedAfterClose = window.ZL_CODE_VIEWER._internal.getState().findOpen;

console.log(JSON.stringify({
  resultsWhileSearchOpen,
  viewerStillOpen,
  findStillClosed,
  ctrlFAfterClose,
  findOpenedAfterClose,
}));
"""
    )
    out = _node_run(script)
    assert out["resultsWhileSearchOpen"] == {
        "ctrlF": False,
        "ctrlG": False,
        "altS": False,
        "altZ": False,
        "altLeft": False,
        "esc": False,
        "tab": False,
    }
    assert out["viewerStillOpen"] is True
    assert out["findStillClosed"] is True
    assert out["ctrlFAfterClose"] is True
    assert out["findOpenedAfterClose"] is True


def test_code_viewer_git_top_of_file_deletion_and_back_hash_and_health_dismissal() -> (
    None
):
    """Top-of-file deletedAfter:[0] styles line 1 with .is-git-deleted-before, Back closes without touching hash, and live health dismissals invalidate annCache."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
// 1. Setup location + history for Back hashchange test
const replaceCalls = [];
window.location = {
  href: 'http://127.0.0.1:8765/#view=programs',
  origin: 'http://127.0.0.1:8765',
  pathname: '/',
  search: '',
  hash: '#view=programs',
};
window.history = {
  state: null,
  replaceState(_s, _t, url) {
    replaceCalls.push(url);
    const idx = String(url).indexOf('#');
    window.location.hash = idx >= 0 ? String(url).slice(idx) : '';
    window.location.href = 'http://127.0.0.1:8765/' + window.location.hash;
  },
};

// 2. Setup live health issue + dynamic SC.healthDismissed toggle
const dismissedIds = new Set();
graph.health = {
  issues: [
    {
      id: 'ISS-TOP-1',
      severity: 'high',
      title: 'Missing error handler',
      detail: 'Add ON ERROR',
      kind: 'error_handling',
      locations: [{ file: 'cbl/ORDMAIN.cbl', line: 2 }],
    },
  ],
  dismissed: [],
};
SC.healthDismissed = (iss) => Boolean(iss && dismissedIds.has(iss.id));
window.ZL_CODE_VIEWER.clearCache();

// 3. Setup live source + git diff with deletedAfter: [0] (lines deleted before line 1)
window.FLOORPLAN_SERVER = { token: 'tok-1', source: true, sourceGit: true, graphSha: 'sha-top' };
sandbox.fetch = (url) => {
  if (url.startsWith('/api/source/git?')) {
    return Promise.resolve({
      ok: true, status: 200,
      json: () => Promise.resolve({
        available: true,
        path: 'cbl/ORDMAIN.cbl',
        base: 'HEAD',
        status: 'modified',
        added: [],
        modified: [],
        deletedAfter: [0],
        hunks: [
          {
            oldStart: 1, oldCount: 2, newStart: 0, newCount: 0,
            oldLines: ['       * OLD HEADER 1', '       * OLD HEADER 2'],
            newLines: [],
          },
        ],
      }),
    });
  }
  return Promise.resolve({
    ok: true, status: 200,
    json: () => Promise.resolve({
      path: 'cbl/ORDMAIN.cbl', name: 'ORDMAIN', language: 'COBOL', kind: 'program',
      totalLines: 3, startLine: 1, endLine: 3, hasMore: false, truncated: false,
      lines: [
        '       IDENTIFICATION DIVISION.',
        '       PROGRAM-ID. ORDMAIN.',
        '       GOBACK.',
      ],
      outline: [],
    }),
  });
};

const drawer = document.getElementById('zl-code-drawer');
const viewport = drawer.querySelector('[data-role="viewport"]');
const styleText = head.children.map((c) => c.textContent || '').join('\n');

(async () => {
  window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl', { line: 2, query: 'ORDMAIN', caseSensitive: true, regex: true });
  await new Promise((r) => setTimeout(r, 30));

  const html = viewport.innerHTML;
  const line1Tag = (html.match(/<div class="[^"]*" data-line="1">/) || [''])[0];
  const st = window.ZL_CODE_VIEWER._internal.getState();

  // Health annotations before & after live dismissal (without changing graph or graphSha)
  const annBefore = window.ZL_CODE_VIEWER._internal.buildLineAnnotations('cbl/ORDMAIN.cbl');
  dismissedIds.add('ISS-TOP-1');
  const annAfter = window.ZL_CODE_VIEWER._internal.buildLineAnnotations('cbl/ORDMAIN.cbl');

  // Browser Back removes code= from hash -> hashchange closes viewer WITHOUT calling replaceState
  const replaceCountBeforeBack = replaceCalls.length;
  window.location.hash = '#view=programs';
  (windowListeners.get('hashchange') || []).forEach((fn) => fn());
  const openAfterBack = window.ZL_CODE_VIEWER.isOpen();
  const replaceCountAfterBack = replaceCalls.length;

  console.log(JSON.stringify({
    line1HasDelBefore: line1Tag.includes('is-git-deleted-before'),
    line1HasDelAfter: line1Tag.includes('is-git-deleted-after'),
    cssHasTopEdgeRule: styleText.includes('.zl-cv-row.is-git-deleted-before .zl-cv-git-bar::before') && styleText.includes('top: 0;'),
    prefilledFind: { query: st.findQuery, caseSensitive: st.findCase, regex: st.findRegex },
    issueCountBefore: annBefore.issueCount,
    issueCountAfter: annAfter.issueCount,
    openAfterBack,
    replaceCalledDuringBackClose: replaceCountAfterBack > replaceCountBeforeBack,
  }));
})();
"""
    )
    out = _node_run(script)
    assert out == {
        "line1HasDelBefore": True,
        "line1HasDelAfter": False,
        "cssHasTopEdgeRule": True,
        "prefilledFind": {"query": "ORDMAIN", "caseSensitive": True, "regex": True},
        "issueCountBefore": 1,
        "issueCountAfter": 0,
        "openAfterBack": False,
        "replaceCalledDuringBackClose": False,
    }


def test_code_viewer_progressive_hydration_scroll_compensation_and_visible_line() -> (
    None
):
    """Upward chunk hydration compensates scrollHeight delta, and reload/diff toggle hydrate around the currently visible line."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
const rafQueue = [];
sandbox.requestAnimationFrame = (fn) => {
  rafQueue.push(fn);
  return rafQueue.length;
};

// Build a 1000-line file and mock viewport slots + scrollHeight growth on prepend
const drawer = document.getElementById('zl-code-drawer');
const viewport = drawer.querySelector('[data-role="viewport"]');
let mockScrollHeight = 20000;
Object.defineProperty(viewport, 'scrollHeight', {
  get() { return mockScrollHeight; },
  configurable: true,
});

const aboveSlot = makeEl('div');
const bodySlot = makeEl('div');
const belowSlot = makeEl('div');
bodySlot.insertAdjacentHTML = (pos, html) => {
  if (pos === 'afterbegin') {
    // Simulate wrapped lines / inline diff above adding +140px beyond nominal line height
    mockScrollHeight += 140;
    bodySlot._innerHTML = html + bodySlot._innerHTML;
  } else {
    bodySlot._innerHTML += html;
  }
};
const origViewportQs = viewport.querySelector.bind(viewport);
viewport.querySelector = (sel) => {
  if (sel === '[data-slot="above"]') return aboveSlot;
  if (sel === '[data-slot="body"]') return bodySlot;
  if (sel === '[data-slot="below"]') return belowSlot;
  return origViewportQs(sel);
};

window.FLOORPLAN_SERVER = { token: 'tok-1', source: true, sourceGit: false, graphSha: 'sha-hyd' };
const bigLines = Array.from({ length: 1000 }, (_, i) => `       MOVE ${i + 1} TO WS-VAL.`);
sandbox.fetch = () => Promise.resolve({
  ok: true, status: 200,
  json: () => Promise.resolve({
    path: 'cbl/ORDMAIN.cbl', name: 'ORDMAIN', language: 'COBOL', kind: 'program',
    totalLines: 1000, startLine: 1, endLine: 1000, hasMore: false, truncated: false,
    lines: bigLines,
    outline: [],
  }),
});

(async () => {
  // 1. Open near line 800 so winStart=649, winEnd=1000 (hi === total -> first rAF prepends upward!)
  window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl', { line: 800 });
  await new Promise((r) => setTimeout(r, 20));
  viewport.scrollTop = 15800;
  // Drain queued rAF callbacks (skip initial focus rAF, run hydration step)
  const stepFns = rafQueue.splice(0, rafQueue.length);
  for (const fn of stepFns) fn();
  const scrollAfterFirstPrepend = viewport.scrollTop;

  // 2. Now open at line 1, scroll down to line ~850 (scrollTop = 17000 with lh=20), and trigger live reload
  window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl', { line: 1 });
  await new Promise((r) => setTimeout(r, 20));
  rafQueue.length = 0;
  viewport.scrollTop = 17000;
  const reloadBtn = makeEl('button');
  reloadBtn.dataset.act = 'reload';
  (drawer._listeners.get('click') || []).forEach((fn) => fn({
    target: { closest: (s) => (s === '[data-act]' ? reloadBtn : null) },
  }));
  await new Promise((r) => setTimeout(r, 20));
  const reloadBodyHtml = viewport.innerHTML;
  const reloadScrollTop = viewport.scrollTop;

  // 3. Toggle inline diff while scrolled at 17000 -> also hydrates immediately around line ~850
  rafQueue.length = 0;
  const diffBtn = makeEl('button');
  diffBtn.dataset.act = 'toggle-diff';
  (drawer._listeners.get('click') || []).forEach((fn) => fn({
    target: { closest: (s) => (s === '[data-act]' ? diffBtn : null) },
  }));
  const diffBodyHtml = viewport.innerHTML;
  const diffScrollTop = viewport.scrollTop;

  console.log(JSON.stringify({
    scrollAfterFirstPrepend,
    reloadHydratedLine850: reloadBodyHtml.includes('data-line="850"'),
    reloadScrollTop,
    diffHydratedLine850: diffBodyHtml.includes('data-line="850"'),
    diffScrollTop,
  }));
})();
"""
    )
    out = _node_run(script)
    assert out == {
        "scrollAfterFirstPrepend": 15940,
        "reloadHydratedLine850": True,
        "reloadScrollTop": 17000,
        "diffHydratedLine850": True,
        "diffScrollTop": 17000,
    }


def test_code_viewer_dual_pane_contract_live_and_fallback() -> None:
    """ZL_OPEN_CONTRACT resolves live /api/source/contract, highlights & scrolls right pane, swaps/exits, and falls back offline."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
const drawer = document.getElementById('zl-code-drawer');
const contractBar = drawer.querySelector('[data-role="contract-bar"]');
const splitPane = drawer.querySelector('[data-role="split-pane"]');
const splitBadge = drawer.querySelector('[data-role="split-badge"]');
const splitViewport = drawer.querySelector('[data-role="split-viewport"]');
const scrollCalls = [];
splitViewport.scrollTo = (opts) => {
  scrollCalls.push(opts);
  splitViewport.scrollTop = opts && typeof opts.top === 'number' ? opts.top : 0;
};

const fetched = [];
let contractShouldFail = false;

window.FLOORPLAN_SERVER = {
  token: 'tok-contract',
  source: true,
  sourceContract: true,
  sourceGit: false,
  graphSha: 'sha-contract',
};

sandbox.fetch = (url, opts) => {
  fetched.push({ url, token: opts && opts.headers && opts.headers['X-Floorplan-Token'] });
  if (url.startsWith('/api/source/contract?')) {
    if (contractShouldFail) {
      return Promise.resolve({ ok: false, status: 500, json: () => Promise.resolve({ error: 'boom' }) });
    }
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({
        kind: 'call',
        title: "CALL 'ORDCALC' ↔ PROCEDURE DIVISION USING <script>x</script>",
        summary: 'ORDMAIN calls ORDCALC',
        target: 'ORDCALC',
        left: { path: 'cbl/ORDMAIN.cbl', name: 'ORDMAIN', language: 'COBOL', line: 55, label: "CALL 'ORDCALC'" },
        right: { path: 'cbl/ORDCALC.cbl', name: 'ORDCALC', language: 'COBOL', line: 14, label: 'PROCEDURE DIVISION USING' },
      }),
    });
  }
  const isCalc = url.includes('ORDCALC');
  const lines = isCalc
    ? Array.from({ length: 30 }, (_, i) => (i + 1 === 14 ? '       PROCEDURE DIVISION USING LS-REC.' : `       MOVE ${i + 1} TO WS-X.`))
    : Array.from({ length: 70 }, (_, i) => (i + 1 === 55 ? "           CALL 'ORDCALC' USING WS-REC." : `       MOVE ${i + 1} TO WS-Y.`));
  return Promise.resolve({
    ok: true,
    status: 200,
    json: () => Promise.resolve({
      path: isCalc ? 'cbl/ORDCALC.cbl' : 'cbl/ORDMAIN.cbl',
      name: isCalc ? 'ORDCALC' : 'ORDMAIN',
      language: 'COBOL',
      kind: 'program',
      totalLines: lines.length,
      startLine: 1,
      endLine: lines.length,
      hasMore: false,
      truncated: false,
      lines,
      outline: [],
    }),
  });
};

(async () => {
  // 1. Live /api/source/contract resolution
  await window.ZL_OPEN_CONTRACT({
    leftPath: 'cbl/ORDMAIN.cbl',
    rightPath: 'cbl/ORDCALC.cbl',
    kind: 'call',
    target: 'ORDCALC',
  });
  await new Promise((r) => setTimeout(r, 30));

  const st1 = window.ZL_CODE_VIEWER._internal.getState();
  const splitHtml1 = splitViewport.innerHTML;
  const barHtml1 = contractBar.innerHTML;
  const liveRes = {
    hasGlobalFn: typeof window.ZL_OPEN_CONTRACT === 'function',
    hasApiFn: typeof window.ZL_CODE_VIEWER.openContract === 'function',
    contractReqUrl: fetched[0]?.url || '',
    contractReqToken: fetched[0]?.token || '',
    hasSplitClass: drawer.classList.contains('has-split'),
    splitVisible: !splitPane.hidden,
    barVisible: !contractBar.hidden,
    barEscapedXss: !barHtml1.includes('<script>') && barHtml1.includes('&lt;script&gt;'),
    barHasAnchors: barHtml1.includes('ORDMAIN L55') && barHtml1.includes('ORDCALC L14'),
    leftPath: st1.path,
    leftLine: st1.hlStart,
    rightPath: st1.split.path,
    rightLine: st1.split.hlStart,
    splitBadgeVisible: !splitBadge.hidden,
    splitBadgeText: splitBadge.textContent,
    rightLineHighlighted: splitHtml1.includes('class="zl-cv-row is-hl" data-split-line="14"'),
    rightScrolledSmooth: scrollCalls.some((c) => c && c.behavior === 'smooth' && typeof c.top === 'number'),
  };

  // 2. Swap panes in contract mode keeps contract banner active & swaps anchors
  const swapBtn = makeEl('button');
  swapBtn.dataset.act = 'contract-swap';
  (drawer._listeners.get('click') || []).forEach((fn) => fn({
    target: { closest: (s) => (s === '[data-act]' ? swapBtn : null) },
  }));
  await new Promise((r) => setTimeout(r, 30));
  const stSwap = window.ZL_CODE_VIEWER._internal.getState();
  const swapRes = {
    primaryPath: stSwap.path,
    splitPath: stSwap.split.path,
    contractStillActive: stSwap.contract.active,
    swappedAnchors: contractBar.innerHTML.includes('ORDCALC L14') && contractBar.innerHTML.includes('ORDMAIN L55'),
    rightBadgeAfterSwap: splitBadge.textContent,
  };

  // 3. Exit contract hides contract bar & closes split pane
  const exitBtn = makeEl('button');
  exitBtn.dataset.act = 'contract-exit';
  (drawer._listeners.get('click') || []).forEach((fn) => fn({
    target: { closest: (s) => (s === '[data-act]' ? exitBtn : null) },
  }));
  const stExit = window.ZL_CODE_VIEWER._internal.getState();
  const exitRes = {
    contractActive: stExit.contract.active,
    barHidden: contractBar.hidden,
    splitHidden: splitPane.hidden,
    hasSplitClass: drawer.classList.contains('has-split'),
  };

  // 4. Server failure gracefully falls back to client-side SC.graph resolution (calls line 55)
  contractShouldFail = true;
  await window.ZL_CODE_VIEWER.openContract({
    leftPath: 'cbl/ORDMAIN.cbl',
    rightPath: 'cbl/ORDCALC.cbl',
    target: 'ORDCALC',
  });
  await new Promise((r) => setTimeout(r, 30));
  const stFailFallback = window.ZL_CODE_VIEWER._internal.getState();
  const failRes = {
    active: stFailFallback.contract.active,
    leftLine: stFailFallback.hlStart,
    rightPath: stFailFallback.split.path,
    splitOpen: stFailFallback.split.open,
  };

  // 4b. Invalid kind (e.g. 'exec') is normalized to allowed /api/source/contract kind (jcl for JCL -> COBOL)
  contractShouldFail = false;
  fetched.length = 0;
  await window.ZL_OPEN_CONTRACT({
    leftPath: 'jcl/ORDJOB.jcl',
    rightPath: 'cbl/ORDMAIN.cbl',
    kind: 'exec',
    target: 'ORDMAIN',
  });
  const normalizedKindUrl = fetched[0]?.url || '';

  // 5. Offline (sourceContract: false) resolves client copybook line 12 & preserves fullscreen
  window.FLOORPLAN_SERVER = { token: '', source: false, sourceContract: false };
  const fsBtn = makeEl('button');
  fsBtn.dataset.act = 'fullscreen';
  (drawer._listeners.get('click') || []).forEach((fn) => fn({
    target: { closest: (s) => (s === '[data-act]' ? fsBtn : null) },
  }));
  await window.ZL_OPEN_CONTRACT({
    leftPath: 'cbl/ORDMAIN.cbl',
    rightPath: 'cpy/ORDREC.cpy',
  });
  const stOff = window.ZL_CODE_VIEWER._internal.getState();
  const offlineRes = {
    kind: stOff.contract.kind,
    leftLine: stOff.hlStart,
    rightPath: stOff.split.path,
    rightHasExcerpt: splitViewport.innerHTML.includes('ORD-REC'),
    keptFullscreen: stOff.layout === 'fullscreen' && drawer.classList.contains('is-fullscreen'),
  };

  console.log(JSON.stringify({ liveRes, swapRes, exitRes, failRes, normalizedKindUrl, offlineRes }));
})();
"""
    )
    out = _node_run(script)
    assert out["liveRes"] == {
        "hasGlobalFn": True,
        "hasApiFn": True,
        "contractReqUrl": "/api/source/contract?left=cbl%2FORDMAIN.cbl&right=cbl%2FORDCALC.cbl&kind=call&target=ORDCALC",
        "contractReqToken": "tok-contract",
        "hasSplitClass": True,
        "splitVisible": True,
        "barVisible": True,
        "barEscapedXss": True,
        "barHasAnchors": True,
        "leftPath": "cbl/ORDMAIN.cbl",
        "leftLine": 55,
        "rightPath": "cbl/ORDCALC.cbl",
        "rightLine": 14,
        "splitBadgeVisible": True,
        "splitBadgeText": "PROCEDURE DIVISION USING",
        "rightLineHighlighted": True,
        "rightScrolledSmooth": True,
    }
    assert out["swapRes"] == {
        "primaryPath": "cbl/ORDCALC.cbl",
        "splitPath": "cbl/ORDMAIN.cbl",
        "contractStillActive": True,
        "swappedAnchors": True,
        "rightBadgeAfterSwap": "CALL 'ORDCALC'",
    }
    assert out["exitRes"] == {
        "contractActive": False,
        "barHidden": True,
        "splitHidden": True,
        "hasSplitClass": False,
    }
    assert out["failRes"] == {
        "active": True,
        "leftLine": 55,
        "rightPath": "cbl/ORDCALC.cbl",
        "splitOpen": True,
    }
    assert (
        out["normalizedKindUrl"]
        == "/api/source/contract?left=jcl%2FORDJOB.jcl&right=cbl%2FORDMAIN.cbl&kind=jcl&target=ORDMAIN"
    )
    assert out["offlineRes"] == {
        "kind": "copy",
        "leftLine": 12,
        "rightPath": "cpy/ORDREC.cpy",
        "rightHasExcerpt": True,
        "keptFullscreen": True,
    }


def test_code_viewer_ego_neighborhood_and_navigation_trail() -> None:
    """Ego/Neighborhood strip computes In->[Current]->Out with +N cap, click/Shift+Click/split actions, mobile default, and 8-hop branching trail."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
// Enrich graph with JCL flow, caller, multiple callees/copybooks/screens/datasets (>4 outputs)
graph.files.push(
  { p: 'cbl/CALLER1.cbl', name: 'CALLER1', l: 'COBOL', kind: 'program', loc: 50 },
  { p: 'cbl/SUB2.cbl', name: 'SUB2', l: 'COBOL', kind: 'program', loc: 30 },
  { p: 'cbl/SUB3.cbl', name: 'SUB3', l: 'COBOL', kind: 'program', loc: 30 },
  { p: 'bms/ORDMAP.bms', name: 'ORDMAP', l: 'BMS', kind: 'bms', loc: 20 },
  { p: 'cbl/F5.cbl', name: 'F5', l: 'COBOL', kind: 'program', loc: 10 },
  { p: 'cbl/F6.cbl', name: 'F6', l: 'COBOL', kind: 'program', loc: 10 },
  { p: 'cbl/F7.cbl', name: 'F7', l: 'COBOL', kind: 'program', loc: 10 },
  { p: 'cbl/F8.cbl', name: 'F8', l: 'COBOL', kind: 'program', loc: 10 },
  { p: 'cbl/F9.cbl', name: 'F9', l: 'COBOL', kind: 'program', loc: 10 }
);
graph.flows = [
  { id: 'fl-ord', title: 'ORDJOB', about: 'jcl/ORDJOB.jcl', steps: [{ ref: 'f:jcl/ORDJOB.jcl' }, { ref: 'f:cbl/ORDMAIN.cbl' }] },
];
graph.screens = [{ name: 'ORDMAP', file: 'bms/ORDMAP.bms', program: 'ORDMAIN' }];
graph.code['cbl/CALLER1.cbl'] = { calls: [['ORDMAIN', [22], 'cbl/ORDMAIN.cbl']] };
graph.code['cbl/ORDMAIN.cbl'].calls.push(
  ['SUB2', [60], 'cbl/SUB2.cbl'],
  ['SUB3', [65], 'cbl/SUB3.cbl']
);
window.ZL_CODE_VIEWER.clearCache();

const drawer = document.getElementById('zl-code-drawer');
const egoEl = drawer.querySelector('[data-role="ego"]');
const trailEl = drawer.querySelector('[data-role="trail"]');
const inn = window.ZL_CODE_VIEWER._internal;

// 1. Desktop default: Ego strip is ON and shows Inputs -> [ORDMAIN] -> Outputs (capped at 4 with +N)
window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl', { line: 42 });
const egoData = inn.buildEgoNeighborhood('cbl/ORDMAIN.cbl');
const egoHtmlCollapsed = egoEl.innerHTML;
const desktopVisible = !egoEl.hidden && inn.getState().egoOpen === true;
const hasPlusMore = egoHtmlCollapsed.includes('data-act="ego-more-out"') && egoHtmlCollapsed.includes('+2');

// Click +2 to expand outputs -> shows all 6 outputs & −less
const moreOutBtn = makeEl('button');
moreOutBtn.dataset.act = 'ego-more-out';
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-act]' ? moreOutBtn : null) },
}));
const egoHtmlExpanded = egoEl.innerHTML;
const expandedHasMap = egoHtmlExpanded.includes('ORDMAP') && egoHtmlExpanded.includes('−less');

// 2. Click inline ↔ button on an output neighbor -> opens Dual-Pane Contract View
const contractBtn = makeEl('button');
contractBtn.dataset.egoContractPath = 'cbl/ORDCALC.cbl';
contractBtn.dataset.egoContractSide = 'out';
contractBtn.dataset.egoContractKind = 'call';
contractBtn.dataset.egoContractTarget = 'ORDCALC';
contractBtn.dataset.egoContractLine = '55';
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-ego-contract-path]' ? contractBtn : null) },
}));
const afterSplitBtn = inn.getState();

// 3. Shift+Click on an INPUT neighbor chip -> opens Contract View with input on LEFT, current on RIGHT
const inChip = makeEl('button');
inChip.dataset.egoPath = 'cbl/CALLER1.cbl';
inChip.dataset.egoSide = 'in';
inChip.dataset.egoKind = 'call';
inChip.dataset.egoTarget = 'ORDMAIN';
inChip.dataset.egoLine = '22';
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  shiftKey: true,
  target: { closest: (s) => (s === '[data-ego-path]' ? inChip : null) },
}));
const afterShiftClickIn = inn.getState();

// 4. Normal click on neighbor chip jumps to it and appends to Navigation Trail
window.ZL_OPEN_CODE('jcl/ORDJOB.jcl', { line: 5 });
const outChip = makeEl('button');
outChip.dataset.egoPath = 'cbl/ORDMAIN.cbl';
outChip.dataset.egoSide = 'out';
outChip.dataset.egoKind = 'call';
outChip.dataset.egoTarget = 'ORDMAIN';
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  shiftKey: false,
  target: { closest: (s) => (s === '[data-ego-path]' ? outChip : null) },
}));
window.ZL_OPEN_CODE('cbl/ORDCALC.cbl', { line: 14 });
window.ZL_OPEN_CODE('cpy/ORDREC.cpy', { line: 10 });
const trailBeforeBack = inn.getState().trail.map((t) => `${t.name}:${t.line}`);
const trailIdxBeforeBack = inn.getState().trailIdx;

// Click hop earlier in trail (index of ORDMAIN) -> jumps back WITHOUT erasing forward hops!
const ordMainIdx = inn.getState().trail.findIndex((t) => t.path === 'cbl/ORDMAIN.cbl');
const hopBtn = makeEl('button');
hopBtn.dataset.trailIdx = String(ordMainIdx);
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-trail-idx]' ? hopBtn : null) },
}));
const afterTrailJump = inn.getState();
const trailHtmlAfterJump = trailEl.innerHTML;

// Branching to a new file trims forward hops
window.ZL_OPEN_CODE('jcl/ORDPROC.proc', { line: 3 });
const trailAfterBranch = inn.getState().trail.map((t) => t.name);

// Open 9 more files -> trail capped at 8 hops max
for (const p of ['cbl/F5.cbl', 'cbl/F6.cbl', 'cbl/F7.cbl', 'cbl/F8.cbl', 'cbl/F9.cbl', 'cbl/SUB2.cbl', 'cbl/SUB3.cbl', 'bms/ORDMAP.bms', 'cbl/ORDMAIN.cbl']) {
  window.ZL_OPEN_CODE(p);
}
const cappedTrailLen = inn.getState().trail.length;

// 5. Header toggle persists cv-ego in SC.store
const toggleBtn = makeEl('button');
toggleBtn.dataset.act = 'neighborhood';
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-act]' ? toggleBtn : null) },
}));
const afterToggleOff = { hidden: egoEl.hidden, stored: storeMem.get('cv-ego') };
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-act]' ? toggleBtn : null) },
}));
const afterToggleOn = { hidden: egoEl.hidden, stored: storeMem.get('cv-ego') };

console.log(JSON.stringify({
  desktopVisible,
  inKinds: egoData.inputs.map((x) => `${x.kind}:${x.name}`),
  outKinds: egoData.outputs.map((x) => `${x.kind}:${x.name}`),
  hasPlusMore,
  expandedHasMap,
  splitContractLeft: afterSplitBtn.contract.leftPath,
  splitContractRight: afterSplitBtn.contract.rightPath,
  shiftInLeft: afterShiftClickIn.contract.leftPath,
  shiftInRight: afterShiftClickIn.contract.rightPath,
  trailVisible: !trailEl.hidden,
  trailBeforeBackLen: trailBeforeBack.length,
  trailIdxBeforeBack,
  jumpedBackPath: afterTrailJump.path,
  keptForwardCount: afterTrailJump.trail.length,
  hasForwardClass: trailHtmlAfterJump.includes('is-forward'),
  trailAfterBranchLastTwo: trailAfterBranch.slice(-2),
  trailTrimmedAfterBranch: trailAfterBranch.length < afterTrailJump.trail.length,
  cappedTrailLen,
  afterToggleOff,
  afterToggleOn,
}));
"""
    )
    out = _node_run(script)
    assert out["desktopVisible"] is True
    assert "jcl:ORDJOB" in out["inKinds"]
    assert "tran:ORD1" in out["inKinds"]
    assert "call:CALLER1" in out["inKinds"]
    assert "call:ORDCALC" in out["outKinds"]
    assert "copy:ORDREC" in out["outKinds"]
    assert "data:PROD.ORDERS" in out["outKinds"]
    assert "screen:ORDMAP" in out["outKinds"]
    assert out["hasPlusMore"] is True
    assert out["expandedHasMap"] is True
    assert out["splitContractLeft"] == "cbl/ORDMAIN.cbl"
    assert out["splitContractRight"] == "cbl/ORDCALC.cbl"
    assert out["shiftInLeft"] == "cbl/CALLER1.cbl"
    assert out["shiftInRight"] == "cbl/ORDMAIN.cbl"
    assert out["trailVisible"] is True
    assert out["jumpedBackPath"] == "cbl/ORDMAIN.cbl"
    assert out["keptForwardCount"] == out["trailBeforeBackLen"]
    assert out["hasForwardClass"] is True
    assert out["trailAfterBranchLastTwo"] == ["ORDMAIN.cbl", "ORDPROC.proc"]
    assert out["trailTrimmedAfterBranch"] is True
    assert out["cappedTrailLen"] == 8
    assert out["afterToggleOff"] == {"hidden": True, "stored": False}
    assert out["afterToggleOn"] == {"hidden": False, "stored": True}

    # Verify default OFF on mobile (<= 768px) when cv-ego is not yet persisted
    mobile_script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE.replace(
            "matchMedia() { return { matches: false }; },",
            "matchMedia() { return { matches: true }; },",
        )
        + r"""
window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl');
const drawer = document.getElementById('zl-code-drawer');
const egoEl = drawer.querySelector('[data-role="ego"]');
console.log(JSON.stringify({
  mobileEgoOpen: window.ZL_CODE_VIEWER._internal.getState().egoOpen,
  mobileEgoHidden: egoEl.hidden,
}));
"""
    )
    m_out = _node_run(mobile_script)
    assert m_out == {"mobileEgoOpen": False, "mobileEgoHidden": True}


def test_code_viewer_bidirectional_diagram_sync() -> None:
    """Hover/click emits zl-code-sync (60ms debounce + mouseleave/close clear) and zl-diagram-sync highlights primary & split rows without scrolling."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
const syncEvents = [];
sandbox.CustomEvent = function MockCustomEvent(type, init) {
  this.type = type;
  this.detail = init ? init.detail : null;
};
window.dispatchEvent = (ev) => {
  if (ev && ev.type === 'zl-code-sync') syncEvents.push(ev.detail);
  const fns = windowListeners.get(ev && ev.type) || [];
  for (const fn of fns) fn(ev);
  return true;
};

const inn = window.ZL_CODE_VIEWER._internal;

// 1. Pure parser tests across COBOL & JCL statements + comment masking
const parsed = {
  call: inn.parseLineSyncTarget("           CALL 'ORDCALC' USING WS-REC.", 'COBOL', 'cbl/ORDMAIN.cbl', false, 1),
  copy: inn.parseLineSyncTarget("       COPY ORDREC.", 'COBOL', 'cbl/ORDMAIN.cbl', false, 2),
  cicsLink: inn.parseLineSyncTarget("           EXEC CICS LINK PROGRAM('ORDCALC') END-EXEC.", 'COBOL', 'cbl/ORDMAIN.cbl', false, 3),
  cicsMap: inn.parseLineSyncTarget("           EXEC CICS SEND MAP('M1') MAPSET('ORDMAP') END-EXEC.", 'COBOL', 'cbl/ORDMAIN.cbl', false, 4),
  sql: inn.parseLineSyncTarget("           EXEC SQL SELECT ID FROM ORDERS_TBL END-EXEC.", 'COBOL', 'cbl/ORDMAIN.cbl', false, 5),
  assign: inn.parseLineSyncTarget("           SELECT ORD-FILE ASSIGN TO UT-S-ORDOUT.", 'COBOL', 'cbl/ORDMAIN.cbl', false, 6),
  jclPgm: inn.parseLineSyncTarget("//STEP01  EXEC PGM=ORDMAIN", 'JCL', 'jcl/ORDJOB.jcl', false, 7),
  jclDd: inn.parseLineSyncTarget("//ORDOUT  DD DSN=PROD.ORDERS,DISP=SHR", 'JCL', 'jcl/ORDJOB.jcl', false, 8),
  comment: inn.parseLineSyncTarget("000100*    CALL 'ORDCALC'.", 'COBOL', 'cbl/ORDMAIN.cbl', true, 9),
};

// 2. Open primary + split pane with real mock rows for querySelectorAll
const drawer = document.getElementById('zl-code-drawer');
const viewport = drawer.querySelector('[data-role="viewport"]');
const splitViewport = drawer.querySelector('[data-role="split-viewport"]');

function makeRowsFor(count, attrName) {
  return Array.from({ length: count }, (_, i) => {
    const r = makeEl('div');
    r.classList.add('zl-cv-row');
    r.setAttribute(attrName, String(i + 1));
    if (attrName === 'data-line') r.dataset.line = String(i + 1);
    else r.dataset.splitLine = String(i + 1);
    return r;
  });
}

const primaryRows = makeRowsFor(4, 'data-line');
const splitRows = makeRowsFor(3, 'data-split-line');
viewport.querySelectorAll = (sel) => (sel.includes('data-line') ? primaryRows : []);
splitViewport.querySelectorAll = (sel) => (sel.includes('data-split-line') ? splitRows : []);

window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl', {
  embeddedText: [
    '       COPY ORDREC.',
    "       CALL 'ORDCALC' USING WS-REC.",
    '       EXEC SQL SELECT ID FROM ORDERS_TBL END-EXEC.',
    '       GOBACK.',
  ].join('\n'),
  embeddedLine: 1,
});
window.ZL_CODE_VIEWER.openSplit('cbl/ORDCALC.cbl', {
  embeddedText: [
    '       PROCEDURE DIVISION.',
    '       COPY ORDREC.',
    '       GOBACK.',
  ].join('\n'),
  embeddedLine: 1,
});

// 3. Diagram -> Code sync via window zl-diagram-sync event (highlights BOTH panes without changing scrollTop!)
viewport.scrollTop = 240;
splitViewport.scrollTop = 180;
window.dispatchEvent(new sandbox.CustomEvent('zl-diagram-sync', {
  detail: { active: true, toPath: 'cpy/ORDREC.cpy', target: 'ORDREC', kind: 'copy' },
}));
const primaryMatchesOn = primaryRows.filter((r) => r.classList.contains('is-sync-match')).map((r) => r.dataset.line);
const splitMatchesOn = splitRows.filter((r) => r.classList.contains('is-sync-match')).map((r) => r.dataset.splitLine);
const scrollUnchanged = viewport.scrollTop === 240 && splitViewport.scrollTop === 180;

// Clear via active: false
window.dispatchEvent(new sandbox.CustomEvent('zl-diagram-sync', { detail: { active: false } }));
const primaryMatchesOff = primaryRows.filter((r) => r.classList.contains('is-sync-match')).length;
const splitMatchesOff = splitRows.filter((r) => r.classList.contains('is-sync-match')).length;

// Direct API call ZL_CODE_VIEWER.highlightSyncTarget
const directCount = window.ZL_CODE_VIEWER.highlightSyncTarget({
  active: true,
  storeName: 'ORDERS_TBL',
  kind: 'sql',
});
const directMatchedLines = primaryRows.filter((r) => r.classList.contains('is-sync-match')).map((r) => r.dataset.line);

// 4. Code -> Diagram sync: click row 2 (CALL 'ORDCALC') emits immediately; hover row 3 (SQL) emits after 60ms; mouseleave & close clear it
const row2 = primaryRows[1];
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '.zl-cv-row[data-line]' ? row2 : null) },
}));
const afterClickEvent = syncEvents[syncEvents.length - 1] || null;

const row3 = primaryRows[2];
(viewport._listeners.get('mouseover') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '.zl-cv-row[data-line]' ? row3 : null) },
}));
const countBeforeDebounce = syncEvents.length;

setTimeout(() => {
  const afterHoverEvent = syncEvents[syncEvents.length - 1] || null;
  (viewport._listeners.get('mouseleave') || []).forEach((fn) => fn({}));
  const afterLeaveEvent = syncEvents[syncEvents.length - 1] || null;

  // Trigger another click then close() -> close clears active sync
  (drawer._listeners.get('click') || []).forEach((fn) => fn({
    target: { closest: (s) => (s === '.zl-cv-row[data-line]' ? row2 : null) },
  }));
  window.ZL_CODE_VIEWER.close(false);
  const afterCloseEvent = syncEvents[syncEvents.length - 1] || null;

  console.log(JSON.stringify({
    parsed,
    primaryMatchesOn,
    splitMatchesOn,
    scrollUnchanged,
    primaryMatchesOff,
    splitMatchesOff,
    directCount,
    directMatchedLines,
    afterClickEvent,
    debounced: countBeforeDebounce < syncEvents.length,
    afterHoverEvent,
    afterLeaveEvent,
    afterCloseEvent,
  }));
}, 90);
"""
    )
    out = _node_run(script)
    parsed = out["parsed"]
    assert parsed["call"] == {
        "kind": "call",
        "target": "ORDCALC",
        "targetPath": "cbl/ORDCALC.cbl",
        "storeName": "",
    }
    assert parsed["copy"] == {
        "kind": "copy",
        "target": "ORDREC",
        "targetPath": "cpy/ORDREC.cpy",
        "storeName": "",
    }
    assert parsed["cicsLink"]["kind"] == "call"
    assert parsed["cicsLink"]["target"] == "ORDCALC"
    assert parsed["cicsMap"]["kind"] == "screen"
    assert parsed["cicsMap"]["target"] == "ORDMAP"
    assert parsed["sql"] == {
        "kind": "sql",
        "target": "ORDERS_TBL",
        "targetPath": "ddl/ORDERS.sql",
        "storeName": "ORDERS_TBL",
    }
    assert parsed["assign"]["kind"] == "data"
    assert parsed["assign"]["target"] == "ORDOUT"
    assert parsed["jclPgm"] == {
        "kind": "jcl",
        "target": "ORDMAIN",
        "targetPath": "cbl/ORDMAIN.cbl",
        "storeName": "",
    }
    assert parsed["jclDd"] == {
        "kind": "data",
        "target": "ORDOUT",
        "targetPath": "cpy/ORDREC.cpy",
        "storeName": "PROD.ORDERS",
    }
    assert parsed["comment"] is None

    assert out["primaryMatchesOn"] == ["1"]
    assert out["splitMatchesOn"] == ["2"]
    assert out["scrollUnchanged"] is True
    assert out["primaryMatchesOff"] == 0
    assert out["splitMatchesOff"] == 0
    assert out["directCount"] == 1
    assert out["directMatchedLines"] == ["3"]
    assert out["afterClickEvent"] == {
        "active": True,
        "sourcePath": "cbl/ORDMAIN.cbl",
        "line": 2,
        "kind": "call",
        "target": "ORDCALC",
        "targetPath": "cbl/ORDCALC.cbl",
        "storeName": "",
    }
    assert out["debounced"] is True
    assert out["afterHoverEvent"] == {
        "active": True,
        "sourcePath": "cbl/ORDMAIN.cbl",
        "line": 3,
        "kind": "sql",
        "target": "ORDERS_TBL",
        "targetPath": "ddl/ORDERS.sql",
        "storeName": "ORDERS_TBL",
    }
    assert out["afterLeaveEvent"]["active"] is False
    assert out["afterCloseEvent"]["active"] is False


def test_code_viewer_sequence_flow_button_and_keydown_yield() -> None:
    """Sequence button is hidden when ZL_OPEN_SEQUENCE is unavailable, invokes it when present, and keydown yields while sequence view is open."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
const drawer = document.getElementById('zl-code-drawer');
const seqBtn = drawer.querySelector('[data-act="sequence"]');

// 1. Without ZL_OPEN_SEQUENCE -> button stays hidden
window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl');
const hiddenWithoutApi = seqBtn.hidden;

// 2. With ZL_OPEN_SEQUENCE -> button becomes visible and clicking calls it with active file metadata
const calls = [];
window.ZL_OPEN_SEQUENCE = (opts) => calls.push(opts);
window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl');
const visibleWithApi = !seqBtn.hidden;

(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-act]' ? seqBtn : null) },
}));

// 3. When ZL_SEQUENCE_VIEW is open above code viewer, handleKeydown yields (returns false)
let seqOpen = true;
window.ZL_SEQUENCE_VIEW = { isOpen: () => seqOpen };
const mkEsc = () => ({
  key: 'Escape',
  ctrlKey: false,
  metaKey: false,
  altKey: false,
  shiftKey: false,
  preventDefault() {},
  stopPropagation() {},
  stopImmediatePropagation() {},
});
const consumedWhileSeqOpen = window.ZL_CODE_VIEWER.handleKeydown(mkEsc());
const viewerStillOpen = window.ZL_CODE_VIEWER.isOpen();
seqOpen = false;
const consumedAfterSeqClosed = window.ZL_CODE_VIEWER.handleKeydown(mkEsc());
const viewerClosedAfter = !window.ZL_CODE_VIEWER.isOpen();

console.log(JSON.stringify({
  hiddenWithoutApi,
  visibleWithApi,
  callCount: calls.length,
  callPayload: calls[0] ? {
    path: calls[0].path,
    name: calls[0].name,
    language: calls[0].language,
    kind: calls[0].kind,
  } : null,
  consumedWhileSeqOpen,
  viewerStillOpen,
  consumedAfterSeqClosed,
  viewerClosedAfter,
}));
"""
    )
    out = _node_run(script)
    assert out == {
        "hiddenWithoutApi": True,
        "visibleWithApi": True,
        "callCount": 1,
        "callPayload": {
            "path": "cbl/ORDMAIN.cbl",
            "name": "ORDMAIN",
            "language": "COBOL",
            "kind": "program",
        },
        "consumedWhileSeqOpen": False,
        "viewerStillOpen": True,
        "consumedAfterSeqClosed": True,
        "viewerClosedAfter": True,
    }


def test_code_viewer_ego_dedupe_reverse_data_and_multiline_sql_sync() -> None:
    """Ego strip excludes online flows from JCL and dedupes In chips by path; reverse data links stay out of calledBy; multi-line EXEC SQL body lines emit sync."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
graph.files.push(
  { p: 'cbl/ORDCICS.cbl', name: 'ORDCICS', l: 'COBOL', kind: 'program', loc: 60 },
  { p: 'jcl/NIGHTORD.jcl', name: 'NIGHTORD', l: 'JCL', kind: 'job', loc: 50 }
);
graph.flows = [
  { id: 'all.online.ORDCICS', title: 'ORDCICS', about: 'cbl/ORDCICS.cbl', steps: [{ ref: 'f:cbl/ORDCICS.cbl' }, { ref: 'f:cbl/ORDMAIN.cbl' }] },
  { id: 'all.job.NIGHTORD', title: 'NIGHTORD', about: 'jcl/NIGHTORD.jcl', steps: [{ ref: 'f:jcl/NIGHTORD.jcl' }, { ref: 'f:cbl/ORDMAIN.cbl' }] },
];
graph.links = [
  { a: 'f:jcl/NIGHTORD.jcl', b: 'f:cbl/ORDMAIN.cbl', k: 'exec' },
  { a: 'f:cbl/ORDCICS.cbl', b: 'f:cbl/ORDMAIN.cbl', k: 'call' },
  { a: 'f:cbl/ORDMAIN.cbl', b: 'f:jcl/NIGHTORD.jcl', k: 'data' },
];
graph.code['cbl/ORDCICS.cbl'] = { calls: [['ORDMAIN', [18], 'cbl/ORDMAIN.cbl']] };
window.ZL_CODE_VIEWER.clearCache();

const inn = window.ZL_CODE_VIEWER._internal;

// 1. ORDMAIN inputs: NIGHTORD is JCL (NOT duplicated as CALLER), ORDCICS is CALLER (NOT misclassified as JCL)
const ordMainEgo = inn.buildEgoNeighborhood('cbl/ORDMAIN.cbl');
const ordMainInputs = ordMainEgo.inputs.map((x) => `${x.kind}:${x.tag}:${x.name}`);

// 2. NIGHTORD.jcl: reverse data handoff link ORDMAIN -> NIGHTORD must NOT appear in calledBy or Ego inputs
const nightRels = inn.buildFileRelations('jcl/NIGHTORD.jcl');
const nightCalledBy = (nightRels.sections.find((s) => s.key === 'calledBy') || { items: [] }).items.map((x) => x.name);
const nightEgoInputs = inn.buildEgoNeighborhood('jcl/NIGHTORD.jcl').inputs.map((x) => `${x.kind}:${x.name}`);

// 3. Multi-line EXEC SQL block: hovering L1 (EXEC SQL), L2 (INSERT INTO), L3 (VALUES), L4 (END-EXEC) all sync to ORDERS_TBL;
//    L5 (SUBTRACT A FROM B.) outside EXEC SQL must NOT falsely match!
window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl', {
  embeddedText: [
    '           EXEC SQL',
    '               INSERT INTO ORDERS_TBL (ID, AMT)',
    '               VALUES (:WS-ID, :WS-AMT)',
    '           END-EXEC.',
    '           SUBTRACT WS-DISC FROM WS-AMT.',
    '           EXEC SQL',
    '               SELECT ID INTO :WS-ID',
    '                 FROM ORDERS_TBL',
    '                WHERE ID = :WS-KEY',
    '           END-EXEC.',
  ].join('\n'),
  embeddedLine: 61,
});
const multiSql = {
  l61Exec: inn.parseLineSyncTarget('           EXEC SQL', 'COBOL', 'cbl/ORDMAIN.cbl', false, 61),
  l62Insert: inn.parseLineSyncTarget('               INSERT INTO ORDERS_TBL (ID, AMT)', 'COBOL', 'cbl/ORDMAIN.cbl', false, 62),
  l63Values: inn.parseLineSyncTarget('               VALUES (:WS-ID, :WS-AMT)', 'COBOL', 'cbl/ORDMAIN.cbl', false, 63),
  l64EndExec: inn.parseLineSyncTarget('           END-EXEC.', 'COBOL', 'cbl/ORDMAIN.cbl', false, 64),
  l65Subtract: inn.parseLineSyncTarget('           SUBTRACT WS-DISC FROM WS-AMT.', 'COBOL', 'cbl/ORDMAIN.cbl', false, 65),
  l68From: inn.parseLineSyncTarget('                 FROM ORDERS_TBL', 'COBOL', 'cbl/ORDMAIN.cbl', false, 68),
  l69Where: inn.parseLineSyncTarget('                WHERE ID = :WS-KEY', 'COBOL', 'cbl/ORDMAIN.cbl', false, 69),
};

console.log(JSON.stringify({
  ordMainInputs,
  nightCalledBy,
  nightEgoInputs,
  multiSql,
}));
"""
    )
    out = _node_run(script)
    assert out["ordMainInputs"] == [
        "jcl:JCL:NIGHTORD",
        "tran:TRAN:ORD1",
        "call:CALLER:ORDCICS",
    ]
    assert out["nightCalledBy"] == []
    assert out["nightEgoInputs"] == []
    expected_sql = {
        "kind": "sql",
        "target": "ORDERS_TBL",
        "targetPath": "ddl/ORDERS.sql",
        "storeName": "ORDERS_TBL",
    }
    assert out["multiSql"]["l61Exec"] == expected_sql
    assert out["multiSql"]["l62Insert"] == expected_sql
    assert out["multiSql"]["l63Values"] == expected_sql
    assert out["multiSql"]["l64EndExec"] == expected_sql
    assert out["multiSql"]["l65Subtract"] is None
    assert out["multiSql"]["l68From"] == expected_sql
    assert out["multiSql"]["l69Where"] == expected_sql


def test_code_viewer_large_file_cache_range_refetch() -> None:
    """Reopening a large file without a line after caching a high-line chunk refetches from line 1, and multi-line ranges past cached.endLine also refetch."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
window.FLOORPLAN_SERVER = { token: 'tok-range', source: true, graphSha: 'sha-range' };
const calls = [];

sandbox.fetch = (url) => {
  calls.push(url);
  if (url.includes('line=8000')) {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({
        path: 'cbl/BIG.cbl', name: 'BIG', language: 'COBOL', kind: 'program', inMap: true,
        etag: 'W/"big-1"', mtimeMs: 1000, totalLines: 12000, startLine: 5501, endLine: 10000,
        hasMore: true, truncated: true,
        lines: ['       MOVE 8000 TO A.'],
        outline: [],
      }),
    });
  }
  if (url.includes('line=9990')) {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({
        path: 'cbl/BIG.cbl', name: 'BIG', language: 'COBOL', kind: 'program', inMap: true,
        etag: 'W/"big-2"', mtimeMs: 1000, totalLines: 12000, startLine: 7501, endLine: 12000,
        hasMore: false, truncated: true,
        lines: ['       MOVE 9990 TO B.'],
        outline: [],
      }),
    });
  }
  return Promise.resolve({
    ok: true,
    status: 200,
    json: () => Promise.resolve({
      path: 'cbl/BIG.cbl', name: 'BIG', language: 'COBOL', kind: 'program', inMap: true,
      etag: 'W/"big-3"', mtimeMs: 1000, totalLines: 12000, startLine: 1, endLine: 5000,
      hasMore: true, truncated: true,
      lines: ['       IDENTIFICATION DIVISION.'],
      outline: [],
    }),
  });
};

(async () => {
  // 1. Jump to line 8000 -> caches 5501..10000
  window.ZL_OPEN_CODE('cbl/BIG.cbl', { line: 8000 });
  await new Promise((r) => setTimeout(r, 20));
  const afterHigh = {
    calls: calls.length,
    startLine: window.ZL_CODE_VIEWER._internal.getState().startLine,
    endLine: window.ZL_CODE_VIEWER._internal.getState().endLine,
  };

  // 2. Range inside cached 5501..10000 hits cache (no fetch)
  window.ZL_OPEN_CODE('cbl/BIG.cbl', { line: 8100, endLine: 8120 });
  await new Promise((r) => setTimeout(r, 20));
  const callsAfterInRange = calls.length;

  // 3. Multi-line range starting inside 5501..10000 but ending past 10000 MUST refetch
  window.ZL_OPEN_CODE('cbl/BIG.cbl', { line: 9990, endLine: 10050 });
  await new Promise((r) => setTimeout(r, 20));
  const afterExtendedRange = {
    calls: calls.length,
    lastUrl: calls[calls.length - 1],
    startLine: window.ZL_CODE_VIEWER._internal.getState().startLine,
    endLine: window.ZL_CODE_VIEWER._internal.getState().endLine,
  };

  // 4. Reopening with no line (reqLine === 0) when cached starts at 7501 MUST refetch from line 1
  window.ZL_OPEN_CODE('cbl/BIG.cbl');
  await new Promise((r) => setTimeout(r, 20));
  const afterNoLine = {
    calls: calls.length,
    lastUrl: calls[calls.length - 1],
    startLine: window.ZL_CODE_VIEWER._internal.getState().startLine,
    endLine: window.ZL_CODE_VIEWER._internal.getState().endLine,
  };

  // 5. Reopening with no line again when cached starts at 1 hits cache (no fetch)
  window.ZL_OPEN_CODE('cbl/BIG.cbl');
  await new Promise((r) => setTimeout(r, 20));
  const callsAfterLine1Hit = calls.length;

  console.log(JSON.stringify({
    afterHigh,
    callsAfterInRange,
    afterExtendedRange,
    afterNoLine,
    callsAfterLine1Hit,
  }));
})();
"""
    )
    out = _node_run(script)
    assert out["afterHigh"] == {"calls": 1, "startLine": 5501, "endLine": 10000}
    assert out["callsAfterInRange"] == 1
    assert out["afterExtendedRange"]["calls"] == 2
    assert "line=9990" in str(out["afterExtendedRange"]["lastUrl"])
    assert out["afterExtendedRange"]["startLine"] == 7501
    assert out["afterExtendedRange"]["endLine"] == 12000
    assert out["afterNoLine"]["calls"] == 3
    assert "start=1&end=5000" in str(out["afterNoLine"]["lastUrl"])
    assert out["afterNoLine"]["startLine"] == 1
    assert out["afterNoLine"]["endLine"] == 5000
    assert out["callsAfterLine1Hit"] == 3


def test_code_viewer_zl_refresh_reloads_open_split_pane() -> None:
    """zl-refresh (idle) reloads an open secondary split pane in-place while preserving line, label, splitLabel, and scrollTop."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
window.FLOORPLAN_SERVER = { token: 'tok-split', source: true, graphSha: 'sha-split-1' };
const calls = [];
let splitMode = 'v1';

sandbox.fetch = (url, opts = {}) => {
  calls.push({ url, headers: opts.headers || {} });
  if (url.includes('ORDCALC.cbl')) {
    if (splitMode === '304' && opts.headers && opts.headers['If-None-Match'] === 'W/"calc-1"') {
      return Promise.resolve({ ok: false, status: 304 });
    }
    if (splitMode === 'v2') {
      return Promise.resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({
          path: 'cbl/ORDCALC.cbl', name: 'ORDCALC', language: 'COBOL', kind: 'program', inMap: true,
          etag: 'W/"calc-2"', mtimeMs: 2000, totalLines: 3, startLine: 1, endLine: 3,
          hasMore: false, truncated: false,
          lines: [
            '       IDENTIFICATION DIVISION.',
            '       COMPUTE WS-TOTAL = WS-PRICE * 2.',
            '       GOBACK.',
          ],
          outline: [],
        }),
      });
    }
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({
        path: 'cbl/ORDCALC.cbl', name: 'ORDCALC', language: 'COBOL', kind: 'program', inMap: true,
        etag: 'W/"calc-1"', mtimeMs: 1000, totalLines: 3, startLine: 1, endLine: 3,
        hasMore: false, truncated: false,
        lines: [
          '       IDENTIFICATION DIVISION.',
          '       COMPUTE WS-TOTAL = WS-PRICE * 1.',
          '       GOBACK.',
        ],
        outline: [],
      }),
    });
  }
  return Promise.resolve({
    ok: true,
    status: 200,
    json: () => Promise.resolve({
      path: 'cbl/ORDMAIN.cbl', name: 'ORDMAIN', language: 'COBOL', kind: 'program', inMap: true,
      etag: splitMode === 'v2' ? 'W/"main-2"' : 'W/"main-1"',
      mtimeMs: splitMode === 'v2' ? 2000 : 1000,
      totalLines: 2, startLine: 1, endLine: 2, hasMore: false, truncated: false,
      lines: [
        splitMode === 'v2' ? '       CALL "ORDCALC" UPDATED.' : '       CALL "ORDCALC".',
        '       GOBACK.',
      ],
      outline: [],
    }),
  });
};

const drawer = document.getElementById('zl-code-drawer');
const splitViewport = drawer.querySelector('[data-role="split-viewport"]');
const refreshListeners = windowListeners.get('zl-refresh') || [];

(async () => {
  window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl', { line: 1 });
  window.ZL_CODE_VIEWER.openSplit('cbl/ORDCALC.cbl', {
    line: 2,
    label: 'Custom Calc Label',
    splitLabel: 'CALLEE L2',
  });
  await new Promise((r) => setTimeout(r, 25));

  const initialSplitLine = window.ZL_CODE_VIEWER._internal.getState().split.lines[1];
  splitViewport.scrollTop = 180;
  splitViewport.scrollLeft = 12;

  // 1. zl-refresh 'running' must NOT refetch split pane
  const splitCallsBeforeRunning = calls.filter((c) => c.url.includes('ORDCALC.cbl')).length;
  refreshListeners.forEach((fn) => fn({ detail: { state: 'running' } }));
  await new Promise((r) => setTimeout(r, 15));
  const splitCallsAfterRunning = calls.filter((c) => c.url.includes('ORDCALC.cbl')).length;

  // 2. zl-refresh 'idle' with 304 keeps existing lines & scrollTop
  splitMode = '304';
  refreshListeners.forEach((fn) => fn({ detail: { state: 'idle' } }));
  await new Promise((r) => setTimeout(r, 25));
  const splitCallsAfter304 = calls.filter((c) => c.url.includes('ORDCALC.cbl'));
  const sentSplitIfNoneMatch = splitCallsAfter304[splitCallsAfter304.length - 1].headers['If-None-Match'];
  const scrollAfter304 = splitViewport.scrollTop;

  // 3. zl-refresh 'idle' with 200 refreshes split pane lines while preserving line, label, splitLabel, scrollTop
  splitMode = 'v2';
  refreshListeners.forEach((fn) => fn({ detail: { state: 'idle' } }));
  await new Promise((r) => setTimeout(r, 25));
  const st = window.ZL_CODE_VIEWER._internal.getState();

  console.log(JSON.stringify({
    initialSplitLine,
    runningSkipped: splitCallsAfterRunning === splitCallsBeforeRunning,
    sentSplitIfNoneMatch,
    scrollAfter304,
    updatedSplitLine: st.split.lines[1],
    updatedSplitEtag: st.split.etag,
    preservedHlStart: st.split.hlStart,
    preservedLabel: st.split.label,
    preservedSplitLabel: st.split.splitLabel,
    preservedScrollTop: splitViewport.scrollTop,
    preservedScrollLeft: splitViewport.scrollLeft,
    viewportHasUpdatedText: splitViewport.innerHTML.replace(/<[^>]+>/g, '').includes('WS-PRICE * 2'),
    primaryUpdatedLine: st.lines[0],
  }));
})();
"""
    )
    out = _node_run(script)
    assert out == {
        "initialSplitLine": "       COMPUTE WS-TOTAL = WS-PRICE * 1.",
        "runningSkipped": True,
        "sentSplitIfNoneMatch": 'W/"calc-1"',
        "scrollAfter304": 180,
        "updatedSplitLine": "       COMPUTE WS-TOTAL = WS-PRICE * 2.",
        "updatedSplitEtag": 'W/"calc-2"',
        "preservedHlStart": 2,
        "preservedLabel": "Custom Calc Label",
        "preservedSplitLabel": "CALLEE L2",
        "preservedScrollTop": 180,
        "preservedScrollLeft": 12,
        "viewportHasUpdatedText": True,
        "primaryUpdatedLine": '       CALL "ORDCALC" UPDATED.',
    }


def test_code_viewer_cobol_intel_bridge_hooks_and_buttons() -> None:
    """ZL_CODE_VIEWER exposes getState, setFlowHighlights, zl-code-loaded, intel triggers, and keydown yield."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
window.FLOORPLAN_SERVER = { token: 'tok-intel', source: true, graphSha: 'sha-intel-1' };

const dispatched = [];
sandbox.CustomEvent = function MockCustomEvent(type, init) {
  this.type = type;
  this.detail = init ? init.detail : null;
};
window.dispatchEvent = (ev) => {
  dispatched.push({ type: ev.type, detail: ev.detail });
  return true;
};

const bigCobolLines = Array.from({ length: 650 }, (_, idx) => {
  const ln = idx + 1;
  if (ln === 2) return '       MOVE 10 TO WS-AMT.';
  if (ln === 3) return '       IF WS-AMT > 0';
  if (ln === 4) return '       DISPLAY WS-AMT.';
  if (ln === 5) return '       CALL "ORDCALC" USING WS-AMT.';
  if (ln === 520) return '       ADD 1 TO WS-AMT.';
  return `       CONTINUE. *> L${ln}`;
});

sandbox.fetch = (url) => {
  if (url.includes('ORDJOB.jcl')) {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({
        path: 'jcl/ORDJOB.jcl',
        name: 'ORDJOB',
        language: 'JCL',
        kind: 'job',
        inMap: true,
        totalLines: 2,
        startLine: 1,
        endLine: 2,
        hasMore: false,
        truncated: false,
        lines: ['//ORDJOB JOB CLASS=A', '//S1 EXEC PGM=ORDMAIN'],
        outline: [],
        analysis: { dynamics: [] },
      }),
    });
  }
  if (url.includes('ORDCALC.cbl')) {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({
        path: 'cbl/ORDCALC.cbl',
        name: 'ORDCALC',
        language: 'COBOL',
        kind: 'program',
        inMap: true,
        totalLines: 2,
        startLine: 1,
        endLine: 2,
        hasMore: false,
        truncated: false,
        lines: ['       IDENTIFICATION DIVISION.', '       GOBACK.'],
        outline: [],
        analysis: { paragraphs: [], dynamics: [] },
      }),
    });
  }
  return Promise.resolve({
    ok: true,
    status: 200,
    json: () => Promise.resolve({
      path: 'cbl/ORDMAIN.cbl',
      name: 'ORDMAIN',
      language: 'COBOL',
      kind: 'program',
      inMap: true,
      totalLines: bigCobolLines.length,
      startLine: 1,
      endLine: bigCobolLines.length,
      hasMore: false,
      truncated: false,
      lines: bigCobolLines,
      outline: [],
      analysis: {
        paragraphs: [
          {
            name: '1000-MAIN',
            line: 1,
            complexity: 4,
            performedBy: [],
            performs: [{ target: '2000-CALC', thru: '', line: 5, kind: 'perform' }],
            fallthrough: null,
          },
        ],
        dynamics: [],
      },
    }),
  });
};

// Track hydrated chunks for large-file viewport rendering (> 600 lines)
const drawer = document.getElementById('zl-code-drawer');
const viewport = drawer.querySelector('[data-role="viewport"]');
const hydratedChunks = [];
const mockRows = [2, 3, 4, 5].map((ln) => {
  const row = makeEl('div');
  row.dataset.line = String(ln);
  row.classList.add('zl-cv-row');
  return row;
});
viewport.querySelector = (sel) => {
  if (sel === '[data-slot="above"]') return makeEl('div');
  if (sel === '[data-slot="below"]') return makeEl('div');
  if (sel === '[data-slot="body"]') {
    return {
      insertAdjacentHTML(_pos, html) { hydratedChunks.push(String(html)); },
    };
  }
  return null;
};
viewport.querySelectorAll = (sel) => (sel === '.zl-cv-row[data-line]' ? mockRows : []);

const paraTreeBtn = drawer.querySelector('[data-act="para-tree"]');
const dataFlowBtn = drawer.querySelector('[data-act="data-flow"]');

const clickDrawerAct = (act) => {
  const target = {
    dataset: { act },
    closest(sel) {
      if (sel === '[data-act]') return this;
      return null;
    },
  };
  for (const fn of (drawer._listeners.get('click') || [])) {
    fn({ target, shiftKey: false, preventDefault() {}, stopPropagation() {} });
  }
};

(async () => {
  // 1. Without ZL_COBOL_INTEL, para-tree & data-flow stay hidden even on COBOL
  window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl', { line: 2 });
  await new Promise((r) => setTimeout(r, 25));
  const hiddenWithoutIntel = {
    paraTree: paraTreeBtn.hidden,
    dataFlow: dataFlowBtn.hidden,
  };

  // 2. Register ZL_COBOL_INTEL & open split pane -> check getState() snapshot + zl-code-loaded
  const intelCalls = [];
  let intelOpen = false;
  window.ZL_COBOL_INTEL = {
    openParaTree(opts) { intelCalls.push(['para-tree', Boolean(opts)]); },
    openDataFlow(field, opts) { intelCalls.push(['data-flow', field, Boolean(opts)]); },
    close() { intelOpen = false; },
    isOpen() { return intelOpen; },
    handleKeydown() { return false; },
    clearCache() {},
    lookupSymbol() { return null; },
  };
  window.ZL_CODE_VIEWER.openSplit('cbl/ORDCALC.cbl', { line: 1 });
  await new Promise((r) => setTimeout(r, 25));
  window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl', { line: 2 });
  await new Promise((r) => setTimeout(r, 25));

  const visibleOnCobol = {
    paraTree: paraTreeBtn.hidden,
    dataFlow: dataFlowBtn.hidden,
  };

  const snap = window.ZL_CODE_VIEWER.getState();
  const snapKeys = Object.keys(snap).sort();
  // Mutating snapshot arrays must not mutate viewer state
  snap.lines.push('MUTATED');
  snap.splitLines.push('MUTATED');
  const snapAfterMut = window.ZL_CODE_VIEWER.getState();

  // Trigger header buttons
  clickDrawerAct('para-tree');
  clickDrawerAct('data-flow');

  // 3. setFlowHighlights applies live DOM classes + preserves across large-file chunk hydration
  window.ZL_CODE_VIEWER.setFlowHighlights([
    { line: 2, role: 'read' },
    { line: 2, role: 'write' }, // higher rank wins on same line
    { line: 3, role: 'cond' },
    { line: 4, role: 'read' },
    { line: 5, role: 'pass' },
    { line: 520, role: 'write' },
  ]);
  const liveRowClasses = mockRows.map((r) => ({
    line: Number(r.dataset.line),
    write: r.classList.contains('is-flow-write'),
    read: r.classList.contains('is-flow-read'),
    cond: r.classList.contains('is-flow-cond'),
    pass: r.classList.contains('is-flow-pass'),
  }));

  // Same-file jump preserves flowHighlights across chunk hydration (line 520 hydrated in chunk!)
  hydratedChunks.length = 0;
  window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl', { line: 4 });
  await new Promise((r) => setTimeout(r, 25));
  const hydratedHtml = hydratedChunks.join('\n');
  const preservedInHydration = hydratedHtml.includes('is-flow-write') && hydratedHtml.includes('data-line="520"');

  // Clearing with null removes all row classes
  window.ZL_CODE_VIEWER.setFlowHighlights(null);
  const clearedRowClasses = mockRows.every(
    (r) => !r.classList.contains('is-flow-write')
      && !r.classList.contains('is-flow-read')
      && !r.classList.contains('is-flow-cond')
      && !r.classList.contains('is-flow-pass')
  );

  // Re-apply and verify file switch to JCL clears flowHighlights & hides para-tree/data-flow
  window.ZL_CODE_VIEWER.setFlowHighlights([{ line: 2, role: 'write' }]);
  const sizeBeforeSwitch = window.ZL_CODE_VIEWER._internal.getState().flowHighlights.size;
  window.ZL_OPEN_CODE('jcl/ORDJOB.jcl', { line: 1 });
  await new Promise((r) => setTimeout(r, 25));
  const sizeAfterSwitch = window.ZL_CODE_VIEWER._internal.getState().flowHighlights.size;
  const hiddenOnJcl = {
    paraTree: paraTreeBtn.hidden,
    dataFlow: dataFlowBtn.hidden,
  };

  // 4. handleKeydown yields when ZL_COBOL_INTEL.isOpen() is true
  intelOpen = true;
  const escEv1 = {
    key: 'Escape',
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    shiftKey: false,
    preventDefault() {},
    stopPropagation() {},
    stopImmediatePropagation() {},
  };
  const consumedWhenIntelOpen = window.ZL_CODE_VIEWER.handleKeydown(escEv1);
  const stillOpenAfterYield = window.ZL_CODE_VIEWER.isOpen();

  // Re-apply highlights and verify close() clears them once intel is closed
  window.ZL_CODE_VIEWER.setFlowHighlights([{ line: 1, role: 'read' }]);
  intelOpen = false;
  const escEv2 = {
    key: 'Escape',
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    shiftKey: false,
    preventDefault() {},
    stopPropagation() {},
    stopImmediatePropagation() {},
  };
  const consumedWhenIntelClosed = window.ZL_CODE_VIEWER.handleKeydown(escEv2);
  const closedAfterEsc = !window.ZL_CODE_VIEWER.isOpen();
  const sizeAfterClose = window.ZL_CODE_VIEWER._internal.getState().flowHighlights.size;

  console.log(JSON.stringify({
    hiddenWithoutIntel,
    visibleOnCobol,
    hiddenOnJcl,
    snapKeys,
    snapSummary: {
      open: snap.open,
      path: snap.path,
      name: snap.name,
      language: snap.language,
      kind: snap.kind,
      lineCount: snapAfterMut.lines.length,
      startLine: snap.startLine,
      endLine: snap.endLine,
      paraCount: snap.analysis.paragraphs.length,
      splitOpen: snap.splitOpen,
      splitPath: snap.splitPath,
      splitLanguage: snap.splitLanguage,
      splitLineCount: snapAfterMut.splitLines.length,
      splitStartLine: snap.splitStartLine,
    },
    dispatched,
    intelCalls,
    liveRowClasses,
    preservedInHydration,
    clearedRowClasses,
    sizeBeforeSwitch,
    sizeAfterSwitch,
    consumedWhenIntelOpen,
    stillOpenAfterYield,
    consumedWhenIntelClosed,
    closedAfterEsc,
    sizeAfterClose,
  }));
})();
"""
    )
    out = _node_run(script)

    assert out["hiddenWithoutIntel"] == {"paraTree": True, "dataFlow": True}
    assert out["visibleOnCobol"] == {"paraTree": False, "dataFlow": False}
    assert out["hiddenOnJcl"] == {"paraTree": True, "dataFlow": True}
    assert out["snapKeys"] == sorted(
        [
            "open",
            "path",
            "name",
            "language",
            "kind",
            "lines",
            "startLine",
            "endLine",
            "analysis",
            "splitOpen",
            "splitPath",
            "splitLanguage",
            "splitLines",
            "splitStartLine",
        ]
    )
    assert out["snapSummary"] == {
        "open": True,
        "path": "cbl/ORDMAIN.cbl",
        "name": "ORDMAIN",
        "language": "COBOL",
        "kind": "program",
        "lineCount": 650,
        "startLine": 1,
        "endLine": 650,
        "paraCount": 1,
        "splitOpen": True,
        "splitPath": "cbl/ORDCALC.cbl",
        "splitLanguage": "COBOL",
        "splitLineCount": 2,
        "splitStartLine": 1,
    }
    dispatched = out["dispatched"]
    assert any(
        ev
        == {
            "type": "zl-code-loaded",
            "detail": {"path": "cbl/ORDMAIN.cbl", "language": "COBOL"},
        }
        for ev in dispatched
    )
    assert any(
        ev
        == {
            "type": "zl-code-loaded",
            "detail": {"path": "jcl/ORDJOB.jcl", "language": "JCL"},
        }
        for ev in dispatched
    )
    assert out["intelCalls"] == [["para-tree", True], ["data-flow", "", True]]
    assert out["liveRowClasses"] == [
        {"line": 2, "write": True, "read": False, "cond": False, "pass": False},
        {"line": 3, "write": False, "read": False, "cond": True, "pass": False},
        {"line": 4, "write": False, "read": True, "cond": False, "pass": False},
        {"line": 5, "write": False, "read": False, "cond": False, "pass": True},
    ]
    assert out["preservedInHydration"] is True
    assert out["clearedRowClasses"] is True
    assert out["sizeBeforeSwitch"] == 1
    assert out["sizeAfterSwitch"] == 0
    assert out["consumedWhenIntelOpen"] is False
    assert out["stillOpenAfterYield"] is True
    assert out["consumedWhenIntelClosed"] is True
    assert out["closedAfterEsc"] is True
    assert out["sizeAfterClose"] == 0


def test_code_viewer_router_keydown_priority_for_cobol_intel() -> None:
    """95-shell/90-router.js routes Escape to ZL_COBOL_INTEL before ZL_CODE_VIEWER when codeViewer is enabled."""
    router_js = LUCILLE_UI / "95-shell" / "90-router.js"
    script = (
        f"const ROUTER_PATH = {json.dumps(str(router_js))};\n"
        + r"""
const fs = require('fs');
const vm = require('vm');

const winListeners = new Map();
const calls = [];
let codeViewerEnabled = true;
let intelConsumes = true;

const makeBtn = () => ({
  dataset: {},
  classList: { toggle() {}, contains() { return false; } },
  setAttribute() {},
  removeAttribute() {},
  addEventListener() {},
});

const window = {
  location: { hash: '#view=home' },
  history: { pushState() {}, replaceState() {} },
  matchMedia() { return { matches: false }; },
  addEventListener(ev, fn) {
    if (!winListeners.has(ev)) winListeners.set(ev, []);
    winListeners.get(ev).push(fn);
  },
  ZL_SHELL: {
    SC: { toast() {}, fit() {} },
    SERVER: {},
    files: [],
    main: { hidden: false, scrollTop: 0, querySelector() { return null; } },
    sidebar: { querySelectorAll() { return []; } },
    openInMap() {},
    hasCodeViewer: () => codeViewerEnabled,
    openCode() {},
    ensureCodeViewerDocked() {},
    openMockOnMap() {},
    searchBoxHtml() { return ''; },
    bindSearchBox() {},
    pageOf(x) { return x; },
    pagerHtml() { return ''; },
    bindPager() {},
    views: { home() {} },
  },
  ZL_CODE_SEARCH: { handleKeydown() { calls.push('search'); return false; } },
  ZL_SEQUENCE_VIEW: { handleKeydown() { calls.push('sequence'); return false; } },
  ZL_COBOL_INTEL: { handleKeydown() { calls.push('cobol-intel'); return intelConsumes; } },
  ZL_CODE_VIEWER: { handleKeydown() { calls.push('code-viewer'); return true; } },
};

const document = {
  body: { classList: { toggle() {}, add() {}, contains() { return true; } } },
  activeElement: { tagName: 'BODY' },
  getElementById() { return makeBtn(); },
};

const sandbox = {
  window,
  document,
  location: window.location,
  history: window.history,
  URLSearchParams,
  Set,
  Map,
  RegExp,
  Number,
  String,
  Boolean,
  Math,
  encodeURIComponent,
  setTimeout,
  clearTimeout,
  console,
};

vm.runInNewContext(fs.readFileSync(ROUTER_PATH, 'utf8'), sandbox);
const onKeydown = (winListeners.get('keydown') || [])[0];
const mkEsc = () => ({
  key: 'Escape',
  ctrlKey: false,
  metaKey: false,
  altKey: false,
  shiftKey: false,
  preventDefault() {},
  stopPropagation() {},
  stopImmediatePropagation() {},
});

// 1. Intel consumes Escape before code viewer
calls.length = 0;
onKeydown(mkEsc());
const orderWhenIntelConsumes = calls.slice();

// 2. When intel does not consume, falls through to code viewer
intelConsumes = false;
calls.length = 0;
onKeydown(mkEsc());
const orderWhenIntelPasses = calls.slice();

// 3. When code viewer feature flag is disabled, neither intel nor code viewer runs
codeViewerEnabled = false;
intelConsumes = true;
calls.length = 0;
onKeydown(mkEsc());
const orderWhenDisabled = calls.slice();

console.log(JSON.stringify({
  orderWhenIntelConsumes,
  orderWhenIntelPasses,
  orderWhenDisabled,
}));
"""
    )
    out = _node_run(script)
    assert out == {
        "orderWhenIntelConsumes": ["search", "sequence", "cobol-intel"],
        "orderWhenIntelPasses": ["search", "sequence", "cobol-intel", "code-viewer"],
        "orderWhenDisabled": [],
    }


def test_code_viewer_dynamic_indirection_callouts_cobol_and_jcl() -> None:
    """analysis.dynamics renders amber ⚡ gutter markers, ⚡ N dynamic pill cycling, annotation cards, and Ego Strip chips for COBOL & JCL."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
window.FLOORPLAN_SERVER = { token: 'tok-dyn', source: true, graphSha: 'sha-dyn-1' };

const cobolDynamics = [
  { kind: 'dynamic_call', target: 'WS-PGM', line: 3, detail: 'Dynamic CALL resolved at runtime' },
  { kind: 'dynamic_cics', target: 'WS-CICS-PGM', line: 5, detail: 'Dynamic CICS transfer resolved at runtime' },
  { kind: 'dynamic_sql', target: 'SQL', line: 7, detail: 'Dynamic SQL built at runtime <script>' },
];

const jclDynamics = [
  { kind: 'jcl_cond', target: 'COND=(4,LT)', line: 2, detail: 'Conditional JCL execution (COND=/IF)' },
  { kind: 'utility_control_card', target: 'IKJEFT01', line: 4, detail: 'Utility driven by SYSIN/SYSTSIN runtime control cards' },
  { kind: 'jcl_symbolic', target: '&ENV', line: 5, detail: 'JCL symbolic parameter substituted at submit time' },
];

sandbox.fetch = (url) => {
  if (url.includes('ORDJOB.jcl')) {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({
        path: 'jcl/ORDJOB.jcl',
        name: 'ORDJOB',
        language: 'JCL',
        kind: 'job',
        inMap: true,
        totalLines: 6,
        startLine: 1,
        endLine: 6,
        hasMore: false,
        truncated: false,
        lines: [
          '//ORDJOB JOB CLASS=A',
          '//STEP010 EXEC PGM=ORDMAIN,COND=(4,LT)',
          '//STEP020 EXEC PGM=ORDCALC',
          '//STEP030 EXEC PGM=IKJEFT01',
          '//INFILE DD DSN=&ENV..ORDERS,DISP=SHR',
          '//SYSTSIN DD *',
        ],
        outline: [],
        analysis: { dynamics: jclDynamics },
      }),
    });
  }
  if (url.includes('ORDCALC.cbl')) {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({
        path: 'cbl/ORDCALC.cbl',
        name: 'ORDCALC',
        language: 'COBOL',
        kind: 'program',
        inMap: true,
        totalLines: 2,
        startLine: 1,
        endLine: 2,
        hasMore: false,
        truncated: false,
        lines: ['       IDENTIFICATION DIVISION.', '       GOBACK.'],
        outline: [],
        analysis: { dynamics: [] },
      }),
    });
  }
  return Promise.resolve({
    ok: true,
    status: 200,
    json: () => Promise.resolve({
      path: 'cbl/ORDMAIN.cbl',
      name: 'ORDMAIN',
      language: 'COBOL',
      kind: 'program',
      inMap: true,
      totalLines: 8,
      startLine: 1,
      endLine: 8,
      hasMore: false,
      truncated: false,
      lines: [
        '       IDENTIFICATION DIVISION.',
        '       PROCEDURE DIVISION.',
        '           CALL WS-PGM.',
        '           CONTINUE.',
        '           EXEC CICS LINK PROGRAM(WS-CICS-PGM) END-EXEC.',
        '           CONTINUE.',
        '           EXEC SQL EXECUTE IMMEDIATE :WS-STMT END-EXEC.',
        '           GOBACK.',
      ],
      outline: [],
      analysis: { dynamics: cobolDynamics },
    }),
  });
};

const drawer = document.getElementById('zl-code-drawer');
const elBadges = drawer.querySelector('[data-role="badges"]');
const elViewport = drawer.querySelector('[data-role="viewport"]');
const elAnnCard = drawer.querySelector('[data-role="ann-card"]');
const elEgo = drawer.querySelector('[data-role="ego"]');

const clickDrawer = (selMap) => {
  const target = {
    dataset: selMap.dataset || {},
    closest(sel) {
      return selMap.matches && selMap.matches.includes(sel) ? this : null;
    },
  };
  for (const fn of (drawer._listeners.get('click') || [])) {
    fn({ target, shiftKey: false, preventDefault() {}, stopPropagation() {} });
  }
};

(async () => {
  // 1. Open COBOL file with 3 dynamic boundaries
  window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl', { line: 1 });
  await new Promise((r) => setTimeout(r, 25));

  const cobolAnn = window.ZL_CODE_VIEWER._internal.buildLineAnnotations('cbl/ORDMAIN.cbl');
  const otherAnn = window.ZL_CODE_VIEWER._internal.buildLineAnnotations('cbl/ORDCALC.cbl');
  const cobolBadgesHtml = elBadges.innerHTML;
  const cobolViewportHtml = elViewport.innerHTML;
  const cobolEgoCollapsed = elEgo.innerHTML;

  // Cycle through dynamic boundaries via header pill data-act="next-dyn"
  clickDrawer({ dataset: { act: 'next-dyn' }, matches: ['[data-act]', '[data-act="next-dyn"]'] });
  const afterNext1 = {
    hlStart: window.ZL_CODE_VIEWER._internal.getState().hlStart,
    annCardHidden: elAnnCard.hidden,
    annCardHtml: elAnnCard.innerHTML,
  };
  clickDrawer({ dataset: { act: 'next-dyn' }, matches: ['[data-act]', '[data-act="next-dyn"]'] });
  const hlAfterNext2 = window.ZL_CODE_VIEWER._internal.getState().hlStart;
  clickDrawer({ dataset: { act: 'next-dyn' }, matches: ['[data-act]', '[data-act="next-dyn"]'] });
  const afterNext3 = {
    hlStart: window.ZL_CODE_VIEWER._internal.getState().hlStart,
    annCardHtml: elAnnCard.innerHTML,
  };

  // Expand Ego Strip +N dynamic overflow, then click a dynamic chip to jump to line 5
  clickDrawer({ dataset: { act: 'ego-more-dyn' }, matches: ['[data-act]'] });
  const cobolEgoExpanded = elEgo.innerHTML;
  clickDrawer({ dataset: { jumpLine: '5' }, matches: ['[data-jump-line]'] });
  const hlAfterChipJump = window.ZL_CODE_VIEWER._internal.getState().hlStart;

  // 2. Open JCL file with COND=, IKJEFT01, &ENV dynamics
  window.ZL_OPEN_CODE('jcl/ORDJOB.jcl', { line: 1 });
  await new Promise((r) => setTimeout(r, 25));
  const jclAnn = window.ZL_CODE_VIEWER._internal.buildLineAnnotations('jcl/ORDJOB.jcl');
  const jclBadgesHtml = elBadges.innerHTML;
  const jclViewportHtml = elViewport.innerHTML;
  const jclEgoCollapsed = elEgo.innerHTML;

  // 3. Open file with 0 dynamics -> no next-dyn pill and no Runtime ego section
  window.ZL_OPEN_CODE('cbl/ORDCALC.cbl', { line: 1 });
  await new Promise((r) => setTimeout(r, 25));
  const zeroBadgesHtml = elBadges.innerHTML;
  const zeroEgoHtml = elEgo.innerHTML;

  console.log(JSON.stringify({
    cobolDynCount: cobolAnn.dynCount,
    cobolDynLines: cobolAnn.dynLines,
    otherDynCount: otherAnn.dynCount,
    cobolBadgesHtml,
    cobolViewportHtml,
    cobolEgoCollapsed,
    cobolEgoExpanded,
    afterNext1,
    hlAfterNext2,
    afterNext3,
    hlAfterChipJump,
    jclDynCount: jclAnn.dynCount,
    jclDynLines: jclAnn.dynLines,
    jclBadgesHtml,
    jclViewportHtml,
    jclEgoCollapsed,
    zeroBadgesHtml,
    zeroEgoHtml,
  }));
})();
"""
    )
    out = _node_run(script)

    # COBOL dynamics annotations & cache isolation
    assert out["cobolDynCount"] == 3
    assert out["cobolDynLines"] == [3, 5, 7]
    assert out["otherDynCount"] == 0

    # Header badge pill ⚡ 3 dynamic (data-act="next-dyn")
    cobol_badges = str(out["cobolBadgesHtml"])
    assert 'data-act="next-dyn"' in cobol_badges
    assert "⚡ 3 dynamic" in cobol_badges

    # Crisp amber ⚡ gutter marker (zl-cv-ann-dyn) on dynamic lines
    cobol_vp = str(out["cobolViewportHtml"])
    assert "zl-cv-ann-dyn" in cobol_vp
    assert 'data-ann-line="3"' in cobol_vp
    assert ">⚡</button>" in cobol_vp

    # Cycling next-dyn jumps through [3, 5, 7] and renders annotation card with static caveat & XSS escaping
    assert out["afterNext1"]["hlStart"] == 3
    assert out["afterNext1"]["annCardHidden"] is False
    card1 = str(out["afterNext1"]["annCardHtml"])
    assert "DYNAMIC · DYNAMIC CALL" in card1
    assert "WS-PGM" in card1
    assert "Static analysis cannot prove the runtime target." in card1

    assert out["hlAfterNext2"] == 5
    assert out["afterNext3"]["hlStart"] == 7
    card3 = str(out["afterNext3"]["annCardHtml"])
    assert "<script>" not in card3
    assert "&lt;script&gt;" in card3

    # Ego Strip dynamic boundary chips: capped at 2 with +1 overflow, expands cleanly, click jumps to line
    ego_col = str(out["cobolEgoCollapsed"])
    assert "zl-cv-ego-chip is-dyn" in ego_col
    assert "CALL WS-PGM" in ego_col
    assert "CICS WS-CICS-PGM" in ego_col
    assert "DYNAMIC SQL" not in ego_col
    assert 'data-act="ego-more-dyn"' in ego_col
    assert "+1</button>" in ego_col

    ego_exp = str(out["cobolEgoExpanded"])
    assert "DYNAMIC SQL" in ego_exp
    assert "−less</button>" in ego_exp
    assert out["hlAfterChipJump"] == 5

    # JCL dynamics: COND=, IKJEFT01, &ENV
    assert out["jclDynCount"] == 3
    assert out["jclDynLines"] == [2, 4, 5]
    assert 'data-act="next-dyn"' in str(out["jclBadgesHtml"])
    assert "⚡ 3 dynamic" in str(out["jclBadgesHtml"])
    assert "zl-cv-ann-dyn" in str(out["jclViewportHtml"])
    jcl_ego = str(out["jclEgoCollapsed"])
    assert "COND=(4,LT)" in jcl_ego
    assert "IKJEFT01" in jcl_ego
    assert "&amp;ENV" not in jcl_ego  # capped at 2
    assert "+1</button>" in jcl_ego

    # 0 dynamics -> pill and Runtime ego section omitted
    assert 'data-act="next-dyn"' not in str(out["zeroBadgesHtml"])
    assert "is-dynamics" not in str(out["zeroEgoHtml"])


def test_code_viewer_get_meta_lightweight_and_close_cleans_up_cobol_intel() -> None:
    """M3 & M4: getMeta() omits lines/splitLines, and close() notifies ZL_COBOL_INTEL.close(false)."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
const intelCloseCalls = [];
window.ZL_COBOL_INTEL = {
  close(restoreFocus) { intelCloseCalls.push(restoreFocus); },
};

window.ZL_OPEN_CODE('f:cpy/ORDREC.cpy', {
  embeddedText: '       01  ORD-REC.\n           05  ORD-ID PIC 9(5).',
  embeddedLine: 10,
});

const api = window.ZL_CODE_VIEWER;
const metaOpen = api.getMeta();
const stateOpen = api.getState();

api.close(true);
const metaClosed = api.getMeta();

console.log(JSON.stringify({
  hasGetMeta: typeof api.getMeta === 'function',
  metaOpen,
  metaKeys: Object.keys(metaOpen).sort(),
  stateLinesLen: stateOpen.lines.length,
  intelCloseCalls,
  metaClosedOpen: metaClosed.open,
}));
"""
    )
    out = _node_run(script)

    assert out["hasGetMeta"] is True
    assert out["stateLinesLen"] == 2
    assert "lines" not in out["metaOpen"]
    assert "splitLines" not in out["metaOpen"]
    assert out["metaKeys"] == [
        "endLine",
        "kind",
        "language",
        "name",
        "open",
        "path",
        "splitLanguage",
        "splitOpen",
        "splitPath",
        "splitStartLine",
        "startLine",
    ]
    assert out["metaOpen"]["open"] is True
    assert out["metaOpen"]["path"] == "cpy/ORDREC.cpy"
    assert out["metaOpen"]["language"] == "COBOL"
    assert out["metaOpen"]["startLine"] == 10
    assert out["intelCloseCalls"] == [False]
    assert out["metaClosedOpen"] is False


def test_code_viewer_global_search_button_footer_hint_and_peek_metadata() -> None:
    """#zl-cv-global-search-btn, footer hover/search hint, and multi-language peek metadata work."""
    script = (
        f"const CODE_PATH = {json.dumps(str(CODE_VIEWER_JS))};\n"
        + _HARNESS_PRELUDE
        + r"""
const searchCalls = [];
let mockSelection = '';
window.getSelection = () => ({ toString: () => mockSelection });
window.ZL_OPEN_CODE_SEARCH = (q, opts) => {
  searchCalls.push({ q, triggerId: opts?.triggerEl?.id || opts?.triggerEl?.dataset?.act || '' });
};

window.ZL_OPEN_CODE('cbl/ORDMAIN.cbl', {
  embeddedText: '       WORKING-STORAGE SECTION.\n       COPY ORDREC.\n       PROCEDURE DIVISION.',
  embeddedLine: 1,
});

const drawer = document.getElementById('zl-code-drawer');
const globalBtn = document.getElementById('zl-cv-global-search-btn');
const ftrHint = drawer.querySelector('[data-role="ftr-hint"]');
const findInput = drawer.querySelector('[data-role="find-input"]');
const findSearchAllBtn = drawer.querySelector('[data-act="find-search-all"]');

// 1. Click with empty selection & empty find query -> ''
globalBtn.click();

// 2. Set in-file find input -> clicking #zl-cv-global-search-btn forwards find query
findInput.value = 'ORD-ID';
globalBtn.click();

// 3. Selected text takes priority over in-file find query
mockSelection = 'PROD.ORDERS';
globalBtn.click();

// 4. Find-bar "Search All Code" escalate button also triggers repo search
mockSelection = '';
(drawer._listeners.get('click') || []).forEach((fn) => fn({
  target: { closest: (s) => (s === '[data-act]' ? findSearchAllBtn : null) },
}));

// 5. Inline peek exposes getPeek(lineNo) + data-peek-* attributes + HLASM/JCL include detection
const inn = window.ZL_CODE_VIEWER._internal;
inn.togglePeek(2, 'ORDREC', 'cpy/ORDREC.cpy', false, '');
const peekData = window.ZL_CODE_VIEWER.getPeek(2);
const vpHtml = drawer.querySelector('[data-role="viewport"]').innerHTML;
const detHlasm = inn.detectIncludeOnLine('         COPY  ORDREC', 'HLASM', 'asm/A.asm', false);
const detJcl = inn.detectIncludeOnLine('//INC1   INCLUDE MEMBER=ORDPROC', 'JCL', 'jcl/ORDJOB.jcl', false);

console.log(JSON.stringify({
  hasGlobalBtn: Boolean(globalBtn),
  globalBtnId: globalBtn?.id || '',
  globalBtnTitle: globalBtn?.getAttribute('title') || '',
  globalBtnHidden: Boolean(globalBtn?.hidden),
  drawerTemplateHasBtn: drawer.innerHTML.includes('id="zl-cv-global-search-btn"')
    && drawer.innerHTML.includes('title="Search across all code (Ctrl+Shift+F)"')
    && drawer.innerHTML.includes('Search All Code'),
  footerHintText: ftrHint?.textContent || '',
  drawerTemplateHasHint: drawer.innerHTML.includes('Hover any symbol to inspect · Ctrl+Shift+F search all code'),
  searchCalls,
  peekData,
  hasPeekAttrs: vpHtml.includes('data-peek-path="cpy/ORDREC.cpy"') && vpHtml.includes('data-peek-lang="COBOL"'),
  detHlasm,
  detJcl,
}));
"""
    )
    out = _node_run(script)

    assert out["hasGlobalBtn"] is True
    assert out["globalBtnId"] == "zl-cv-global-search-btn"
    assert out["globalBtnTitle"] == "Search across all code (Ctrl+Shift+F)"
    assert out["globalBtnHidden"] is False
    assert out["drawerTemplateHasBtn"] is True
    assert (
        out["footerHintText"]
        == "Hover any symbol to inspect · Ctrl+Shift+F search all code"
    )
    assert out["drawerTemplateHasHint"] is True
    assert [c["q"] for c in out["searchCalls"]] == [
        "",
        "ORD-ID",
        "PROD.ORDERS",
        "ORD-ID",
    ]
    assert out["peekData"]["path"] == "cpy/ORDREC.cpy"
    assert out["peekData"]["language"] == "COBOL"
    assert len(out["peekData"]["lines"]) == 2
    assert out["hasPeekAttrs"] is True
    assert out["detHlasm"]["member"] == "ORDREC"
    assert out["detHlasm"]["path"] == "cpy/ORDREC.cpy"
    assert out["detJcl"]["member"] == "ORDPROC"
    assert out["detJcl"]["path"] == "jcl/ORDPROC.proc"
