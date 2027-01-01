"""Tests for Wave 2C Floorplan Platform UI features:
- Interactive Mock Runner (38-view-mock.js)
- Runtime Reality Heat Map & Dead-in-Prod (32-view-programs.js, 37-view-metrics.js,
  99b-sequence-view.js)
- Cross-Program Field Impact, Strangler-Fig Slice Readiness Planner, and Export Living
  Spec modal (99c-cobol-intel.js, 31-view-domains.js, 32-view-programs.js)
- Strict CSP, [hidden] safety, and codeViewer feature-flag gating.
"""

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

SHELL_DIR = LUCILLE_UI / "95-shell"
MODIFIED_JS_FILES = [
    SHELL_DIR / "38-view-mock.js",
    SHELL_DIR / "32-view-programs.js",
    SHELL_DIR / "31-view-domains.js",
    SHELL_DIR / "37-view-metrics.js",
    LUCILLE_UI / "99b-sequence-view.js",
    LUCILLE_UI / "99c-cobol-intel.js",
]
INTEL_CSS = LUCILLE_UI / "99c-cobol-intel.css"
SEQ_CSS = LUCILLE_UI / "99b-sequence-view.css"
VIEWS_CSS = SHELL_DIR / "styles" / "40-views-specific.css"

_INLINE_HANDLER_RE = re.compile(
    r"\bon(?:click|change|input|submit|keydown|keyup|keypress|mouseover|mouseout|focus|blur|load|error)\s*=",
    re.IGNORECASE,
)
_CSP_RE = re.compile(
    r'<meta\s+http-equiv="Content-Security-Policy"[^>]+content="([^"]+)"'
)


class _AssetExtractor(HTMLParser):
    """Extract inline script/style tag bodies without HTML regex filtering."""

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
        timeout=25,
    )
    assert proc.returncode == 0, (
        f"node failed ({proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    return json.loads(proc.stdout)


# Minimal in-memory DOM harness for Node tests (supports HTML parsing of tags,
# attributes, dataset, querySelector / querySelectorAll, closest, hidden, events).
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
  remove() {
    if (!this.parentNode) return;
    const idx = this.parentNode.children.indexOf(this);
    if (idx >= 0) this.parentNode.children.splice(idx, 1);
    this.parentNode = null;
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
  contains(node) {
    let cur = node;
    while (cur) {
      if (cur === this) return true;
      cur = cur.parentNode;
    }
    return false;
  }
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
        ? el._text + el.children.map(serialize).join('')
        : (el._rawHtml || el._text);
      return `${open}${body}</${tag}>`;
    };
    return this._text + this.children.map(serialize).join('');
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
  // Handle :not([disabled]) or :not([tabindex="-1"])
  if (s.includes(':not([disabled])')) {
    if (el.disabled) return false;
    s = s.replace(/:not\(\[disabled\]\)/g, '');
  }
  if (s.includes(':not([tabindex="-1"])')) {
    if (el.getAttribute('tabindex') === '-1') return false;
    s = s.replace(/:not\(\[tabindex="-1"\]\)/g, '');
  }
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

const VOID_TAGS = new Set(['input', 'br', 'hr', 'img', 'meta', 'link', 'col', 'path', 'line', 'rect', 'circle']);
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
  const winListeners = new Map();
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
    addEventListener(type, fn) {
      if (!winListeners.has(type)) winListeners.set(type, []);
      winListeners.get(type).push(fn);
    },
    dispatchEvent(ev) {
      for (const fn of (winListeners.get(ev.type) || [])) fn(ev);
    },
    matchMedia() { return { matches: false }; },
    location: { href: '' },
  };
  global.window = win;
  global.document = doc;
  global.Event = class Event { constructor(type) { this.type = type; } };
  global.CustomEvent = class CustomEvent { constructor(type, opts) { this.type = type; this.detail = opts?.detail; } };
  global.Blob = class Blob { constructor(parts) { this.parts = parts; } };
  global.URL = { createObjectURL() { return 'blob:test'; }, revokeObjectURL() {} };
  return { win, doc, body, main };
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

async function flushMicrotasks(n = 8) {
  for (let i = 0; i < n; i += 1) {
    await new Promise((r) => setImmediate(r));
  }
}
"""


def test_modified_js_syntax_valid() -> None:
    """Every modified UI JavaScript file parses cleanly with node --check."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    for path in MODIFIED_JS_FILES:
        proc = subprocess.run(
            [node, "--check", str(path)],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        assert proc.returncode == 0, f"node --check failed for {path}:\n{proc.stderr}"


def test_strict_csp_no_inline_event_handlers_and_valid_hashes(
    db: Path, repo: Path
) -> None:
    """Modified UI JS has zero inline event handlers and render_page CSP hashes match."""
    for path in MODIFIED_JS_FILES:
        src = path.read_text(encoding="utf-8")
        hits = _INLINE_HANDLER_RE.findall(src)
        assert not hits, f"Inline event handler(s) found in {path.name}: {hits}"

    graph = build_graph(load_scan(db), repo)
    html = render_page(
        graph,
        server={"token": "plat-tok", "source": True, "graphSha": "sha-plat"},
        code_viewer=True,
    )
    csp_match = _CSP_RE.search(html)
    assert csp_match is not None
    csp = csp_match.group(1)
    scripts, styles = _extract_assets(html)
    assert scripts
    assert styles
    for body in scripts:
        norm = body.replace("\r\n", "\n").replace("\r", "\n")
        digest = base64.b64encode(
            hashlib.sha256(norm.encode("utf-8")).digest()
        ).decode()
        assert f"'sha256-{digest}'" in csp


def test_css_hidden_safety() -> None:
    """New modal/collapsible containers explicitly respect the HTML [hidden] attribute."""
    intel_css = INTEL_CSS.read_text(encoding="utf-8")
    views_css = VIEWS_CSS.read_text(encoding="utf-8")
    assert "#zl-field-impact-modal[hidden]" in intel_css
    assert ".zl-slice-panel[hidden]" in views_css
    assert ".zl-slice-openapi-pre[hidden]" in views_css
    assert ".zl-spec-backdrop[hidden]" in views_css
    assert ".zl-spec-pre[hidden]" in views_css
    assert ".zl-spec-md[hidden]" in views_css
    assert ".zl-mock-case-body[hidden]" in views_css
    assert ".zl-mock-raw-output[hidden]" in views_css


def test_sequence_prod_hint_svg_css() -> None:
    """Live sequence SVG prod-hint pill defines dark and light fill/stroke rules."""
    seq_css = SEQ_CSS.read_text(encoding="utf-8")
    assert ".zl-seq-prod-hint-bg {" in seq_css
    assert ".zl-seq-prod-hint-txt {" in seq_css
    assert ':root[data-theme="light"] .zl-seq-prod-hint-bg {' in seq_css
    assert ':root[data-theme="light"] .zl-seq-prod-hint-txt {' in seq_css
    bg_block = seq_css.split(".zl-seq-prod-hint-bg {", 1)[1].split("}", 1)[0]
    txt_block = seq_css.split(".zl-seq-prod-hint-txt {", 1)[1].split("}", 1)[0]
    assert "fill:" in bg_block and "stroke:" in bg_block
    assert "fill:" in txt_block


def test_mock_runner_live_suites_run_and_fallback() -> None:
    """38-view-mock.js renders Interactive Mock Runner live+cv and falls back cleanly."""
    ctx_js = (SHELL_DIR / "00-context.js").read_text(encoding="utf-8")
    mock_js = (SHELL_DIR / "38-view-mock.js").read_text(encoding="utf-8")

    script = (
        _MINI_DOM_JS
        + "\n"
        + f"""
const CTX_SRC = {json.dumps(ctx_js)};
const MOCK_SRC = {json.dumps(mock_js)};

async function runLiveScenario() {{
  const {{ win, doc, main }} = createDomEnv();
  const openedCode = [];
  const calls = [];
  win.FLOORPLAN_FEATURES = {{ codeViewer: true }};
  win.FLOORPLAN_SERVER = {{ token: 'tok-live', source: true, mockRunner: true }};
  win.ZL_OPEN_CODE = (p, opts) => openedCode.push({{ p, label: opts?.label || '' }});
  win.Floorplan = {{
    h: escHtml,
    hk: escAttr,
    exists: () => true,
    graph: {{
      project: {{ name: 'CardDemo' }},
      files: [
        {{ p: 'cbl/CBACT01C.cbl', name: 'CBACT01C', l: 'cobol', kind: 'program', d: 'Account batch reader', loc: 220 }},
        {{ p: 'cbl/CBACT02C.cbl', name: 'CBACT02C', l: 'cobol', kind: 'program', d: 'Card balance updater', loc: 180 }},
      ],
      nodes: [],
      links: [],
      routes: [],
      datasets: [],
      screens: [],
      code: {{}},
    }},
  }};
  global.fetch = async (url, opts) => {{
    calls.push({{ url, method: opts?.method, token: opts?.headers?.['X-Floorplan-Token'], body: opts?.body ? JSON.parse(opts.body) : null }});
    if (url === '/api/mock/suites') {{
      return {{
        ok: true,
        status: 200,
        text: async () => JSON.stringify({{
          toolchainReady: true,
          toolchainNote: 'GnuCOBOL 3.2 ready',
          suites: [
            {{
              cutFile: 'tests/CBACT01C.cut',
              program: 'cbl/CBACT01C.cbl',
              programName: 'CBACT01C',
              suiteName: 'CBACT01C Suite',
              testCases: 2,
              boundaries: ['CALL', 'VSAM'],
            }},
          ],
        }}),
      }};
    }}
    if (url === '/api/mock/run') {{
      return {{
        ok: true,
        status: 200,
        text: async () => JSON.stringify({{
          ok: false,
          passed: 1,
          failed: 1,
          total: 2,
          command: 'lu mock run tests/CBACT01C.cut',
          cutFile: 'tests/CBACT01C.cut',
          program: 'cbl/CBACT01C.cbl',
          cases: [
            {{
              name: 'Happy path',
              status: 'passed',
              durationMs: 42,
              assertions: [{{ label: 'WS-STATUS', expected: 'OK', actual: 'OK', passed: true }}],
              error: '',
            }},
            {{
              name: 'Invalid account',
              status: 'failed',
              durationMs: 38,
              assertions: [{{ label: 'WS-RC', expected: '00', actual: '12', passed: false }}],
              error: 'Assertion mismatch on WS-RC',
            }},
          ],
          output: 'RUN LOG OK',
          error: '',
        }}),
      }};
    }}
    return {{ ok: false, status: 404, text: async () => JSON.stringify({{ error: 'not found' }}) }};
  }};

  eval(CTX_SRC);
  win.ZL_SHELL.main = main;
  eval(MOCK_SRC);
  win.ZL_SHELL.views.mock();
  await flushMicrotasks();

  const beforeRunHtml = main.innerHTML;
  const uncoveredRows = main.querySelectorAll('.zl-mock-prog-row').map((r) => r.textContent.trim());
  const toggleBtn = doc.getElementById('zl-mock-toggle-all-progs');
  let allProgsRows = [];
  let allProgsHeading = false;
  if (toggleBtn) {{
    toggleBtn.click();
    allProgsRows = main.querySelectorAll('.zl-mock-prog-row').map((r) => r.textContent.trim());
    allProgsHeading = main.innerHTML.includes('All Programs (2)');
    doc.getElementById('zl-mock-toggle-all-progs')?.click();
  }}

  const runBtn = main.querySelector('[data-mock-run-cut="tests/CBACT01C.cut"]');
  if (!runBtn) throw new Error('Run button missing');
  runBtn.click();
  await flushMicrotasks();

  const afterRunHtml = main.innerHTML;
  const caseBodies = main.querySelectorAll('.zl-mock-case-body');
  const passedCollapsed = Boolean(caseBodies[0] && caseBodies[0].hidden);
  const failedExpanded = Boolean(caseBodies[1] && !caseBodies[1].hidden);
  const openProgBtn = main.querySelector('#zl-mock-results-panel [data-mock-code="cbl/CBACT01C.cbl"]');
  if (openProgBtn) openProgBtn.click();

  return {{
    hasRunnerId: beforeRunHtml.includes('id="zl-mock-runner"'),
    noTeaserPill: !beforeRunHtml.includes('Coming soon in UI'),
    hasToolchainReady: beforeRunHtml.includes('Ready to run'),
    hasProgramsWithoutTests: beforeRunHtml.includes('Programs Without Tests (1)'),
    hasToggleBtn: Boolean(toggleBtn),
    uncoveredRowCount: uncoveredRows.length,
    allProgsRowCount: allProgsRows.length,
    allProgsHeading,
    hasSuiteName: beforeRunHtml.includes('CBACT01C Suite'),
    hasPassedSummary: afterRunHtml.includes('1 passed'),
    hasFailedSummary: afterRunHtml.includes('1 failed'),
    passedCollapsed,
    failedExpanded,
    hasAssertDiff: afterRunHtml.includes('WS-RC') && afterRunHtml.includes('00') && afterRunHtml.includes('12') && afterRunHtml.includes('FAIL'),
    openedCode,
    calls,
  }};
}}

async function runFallbackScenario(codeViewer, withServer) {{
  const {{ win, main }} = createDomEnv();
  let fetchCount = 0;
  win.FLOORPLAN_FEATURES = {{ codeViewer }};
  win.FLOORPLAN_SERVER = withServer ? {{ token: 'tok-fb' }} : null;
  win.Floorplan = {{
    h: escHtml,
    hk: escAttr,
    exists: () => true,
    graph: {{
      project: {{ name: 'CardDemo' }},
      files: [
        {{ p: 'cbl/CBACT01C.cbl', name: 'CBACT01C', l: 'cobol', kind: 'program', d: 'Account batch reader', loc: 220 }},
      ],
      nodes: [],
      links: [],
      routes: [],
      datasets: [],
      screens: [],
      code: {{}},
    }},
  }};
  global.fetch = async () => {{ fetchCount += 1; return {{ ok: true, text: async () => '{{}}' }}; }};
  eval(CTX_SRC);
  win.ZL_SHELL.main = main;
  eval(MOCK_SRC);
  win.ZL_SHELL.views.mock();
  await flushMicrotasks();
  return {{
    hasTeaser: main.innerHTML.includes('Coming soon in UI'),
    hasRunner: main.innerHTML.includes('id="zl-mock-runner"'),
    hasCopyBtn: main.innerHTML.includes('zl-copy-btn'),
    fetchCount,
  }};
}}

(async () => {{
  const live = await runLiveScenario();
  const offline = await runFallbackScenario(true, false);
  const flagOff = await runFallbackScenario(false, true);
  console.log(JSON.stringify({{ live, offline, flagOff }}));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
    )

    out = _node_run(script)
    live = out["live"]
    assert live["hasRunnerId"] is True
    assert live["noTeaserPill"] is True
    assert live["hasToolchainReady"] is True
    assert live["hasProgramsWithoutTests"] is True
    assert live["hasToggleBtn"] is True
    assert live["uncoveredRowCount"] == 1
    assert live["allProgsRowCount"] == 2
    assert live["allProgsHeading"] is True
    assert live["hasSuiteName"] is True
    assert live["hasPassedSummary"] is True
    assert live["hasFailedSummary"] is True
    assert live["passedCollapsed"] is True
    assert live["failedExpanded"] is True
    assert live["hasAssertDiff"] is True
    assert len(live["calls"]) == 2
    assert live["calls"][0]["url"] == "/api/mock/suites"
    assert live["calls"][0]["token"] == "tok-live"
    assert live["calls"][1]["url"] == "/api/mock/run"
    assert live["calls"][1]["body"]["cutFile"] == "tests/CBACT01C.cut"
    assert live["openedCode"][0]["p"] == "cbl/CBACT01C.cbl"

    for fb in (out["offline"], out["flagOff"]):
        assert fb["hasTeaser"] is True
        assert fb["hasRunner"] is False
        assert fb["hasCopyBtn"] is True
        assert fb["fetchCount"] == 0


def test_programs_and_metrics_runtime_heatmap_and_absence() -> None:
    """32-view-programs.js and 37-view-metrics.js render runtime tiers/KPIs only when hasStats."""
    ctx_js = (SHELL_DIR / "00-context.js").read_text(encoding="utf-8")
    progs_js = (SHELL_DIR / "32-view-programs.js").read_text(encoding="utf-8")
    metrics_js = (SHELL_DIR / "37-view-metrics.js").read_text(encoding="utf-8")

    script = (
        _MINI_DOM_JS
        + "\n"
        + f"""
const CTX_SRC = {json.dumps(ctx_js)};
const PROGS_SRC = {json.dumps(progs_js)};
const METRICS_SRC = {json.dumps(metrics_js)};

function runWithRuntime(hasStats) {{
  const {{ win, doc, main }} = createDomEnv();
  win.FLOORPLAN_FEATURES = {{ codeViewer: false }};
  win.FLOORPLAN_SERVER = null;
  const runtime = hasStats ? {{
    hasStats: true,
    totalRecords: 3,
    totalExecutions: 451200,
    deadProgramCount: 1,
    hotProgramCount: 1,
    periodDays: 30,
    sources: ['smf30'],
    byKind: {{ program: 3 }},
    byName: {{
      HOTPGM: {{ kind: 'program', executions: 450000, avgMs: 12.4, cpuMs: 4.1, lastRun: '2026-12-30', periodDays: 30, tier: 'hot', dead: false, dynamicTargets: [], source: 'smf30' }},
      WARMPGM: {{ kind: 'program', executions: 1200, avgMs: 4.2, cpuMs: 1.0, lastRun: '2026-12-29', periodDays: 30, tier: 'warm', dead: false, dynamicTargets: [], source: 'smf30' }},
      DEADPGM: {{ kind: 'program', executions: 0, avgMs: null, cpuMs: null, lastRun: null, periodDays: 30, tier: 'dead', dead: true, dynamicTargets: [], source: 'smf30' }},
    }},
  }} : undefined;

  win.Floorplan = {{
    h: escHtml,
    hk: escAttr,
    exists: () => true,
    graph: {{
      project: {{ name: 'ProdApp' }},
      runtime,
      files: [
        {{ p: 'cbl/HOTPGM.cbl', name: 'HOTPGM', l: 'cobol', kind: 'program', d: 'High traffic auth', loc: 400, runtime: hasStats ? runtime.byName.HOTPGM : undefined }},
        {{ p: 'cbl/WARMPGM.cbl', name: 'WARMPGM', l: 'cobol', kind: 'program', d: 'Billing calc', loc: 150, runtime: hasStats ? runtime.byName.WARMPGM : undefined }},
        {{ p: 'cbl/DEADPGM.cbl', name: 'DEADPGM', l: 'cobol', kind: 'program', d: 'Legacy unused module', loc: 80, runtime: hasStats ? runtime.byName.DEADPGM : undefined }},
      ],
      nodes: [],
      links: [],
      routes: [],
      datasets: [],
      screens: [],
      code: {{}},
    }},
  }};

  eval(CTX_SRC);
  win.ZL_SHELL.main = main;
  eval(PROGS_SRC);
  eval(METRICS_SRC);

  win.ZL_SHELL.views.programs();
  const progsAllHtml = main.innerHTML;
  let deadOnlyNames = [];
  let hotOnlyNames = [];
  if (hasStats) {{
    const deadPill = main.querySelector('#zl-prog-rt-pills [data-rt="DEAD"]');
    deadPill.click();
    deadOnlyNames = main.querySelectorAll('#zl-prog-body .zl-row').map((r) => r.dataset.path);
    const hotPill = main.querySelector('#zl-prog-rt-pills [data-rt="HOT"]');
    hotPill.click();
    hotOnlyNames = main.querySelectorAll('#zl-prog-body .zl-row').map((r) => r.dataset.path);
  }}

  win.ZL_SHELL.views.metrics();
  const metricsHtml = main.innerHTML;

  return {{
    progsHasRtPills: progsAllHtml.includes('id="zl-prog-rt-pills"'),
    progsHasActivityBar: progsAllHtml.includes('Activity:') && progsAllHtml.includes('High traffic') && progsAllHtml.includes('Unused'),
    progsHasHotBadge: progsAllHtml.includes('Hot · 450K'),
    progsHasDeadBadge: progsAllHtml.includes('data-rt-tier="dead"') && progsAllHtml.includes('>Unused<'),
    deadOnlyNames,
    hotOnlyNames,
    metricsHasRuntimeSection: metricsHtml.includes('id="zl-runtime-reality"') && metricsHtml.includes('Production Activity'),
    metricsHasTotalExecs: metricsHtml.includes('451.2K'),
    metricsHasDeadList: metricsHtml.includes('Unused in Production') && metricsHtml.includes('DEADPGM'),
    metricsHasTopTraffic: metricsHtml.includes('Busiest Programs') && metricsHtml.includes('HOTPGM'),
  }};
}}

console.log(JSON.stringify({{
  withStats: runWithRuntime(true),
  withoutStats: runWithRuntime(false),
}}));
"""
    )

    out = _node_run(script)
    ws = out["withStats"]
    assert ws["progsHasRtPills"] is True
    assert ws["progsHasActivityBar"] is True
    assert ws["progsHasHotBadge"] is True
    assert ws["progsHasDeadBadge"] is True
    assert ws["deadOnlyNames"] == ["cbl/DEADPGM.cbl"]
    assert ws["hotOnlyNames"] == ["cbl/HOTPGM.cbl"]
    assert ws["metricsHasRuntimeSection"] is True
    assert ws["metricsHasTotalExecs"] is True
    assert ws["metricsHasDeadList"] is True
    assert ws["metricsHasTopTraffic"] is True

    wo = out["withoutStats"]
    assert wo["progsHasRtPills"] is False
    assert wo["progsHasActivityBar"] is False
    assert wo["progsHasHotBadge"] is False
    assert wo["progsHasDeadBadge"] is False
    assert wo["metricsHasRuntimeSection"] is False
    assert wo["metricsHasDeadList"] is False


def test_sequence_view_observed_prod_dynamic_hints() -> None:
    """99b-sequence-view.js renders Prod targets chips with extra height only when dynamicTargets exist."""
    seq_js = (LUCILLE_UI / "99b-sequence-view.js").read_text(encoding="utf-8")

    script = (
        _MINI_DOM_JS
        + "\n"
        + f"""
const SEQ_SRC = {json.dumps(seq_js)};

function runSeq(withRuntime) {{
  const {{ win, doc }} = createDomEnv();
  win.FLOORPLAN_FEATURES = {{ codeViewer: true }};
  const graph = {{
    project: {{ name: 'DynApp' }},
    runtime: withRuntime ? {{
      hasStats: true,
      byName: {{
        ROUTER: {{
          kind: 'program',
          executions: 9000,
          tier: 'hot',
          dead: false,
          dynamicTargets: ['SUBPGM1', 'SUBPGM2'],
        }},
      }},
    }} : undefined,
    files: [
      {{ p: 'cbl/ROUTER.cbl', name: 'ROUTER', l: 'cobol', kind: 'program', d: 'Dynamic router', loc: 120 }},
    ],
    code: {{
      'cbl/ROUTER.cbl': {{ calls: [], copies: [], data: [] }},
    }},
    routes: [{{ m: 'TRAN', path: 'RTR1', f: 'cbl/ROUTER.cbl' }}],
    flows: [],
    links: [],
    nodes: [],
  }};
  win.Floorplan = {{ h: escHtml, hk: escAttr, graph }};
  eval(SEQ_SRC);
  const model = win.ZL_SEQUENCE_VIEW.buildSequenceModel(graph, {{
    mode: 'program',
    path: 'cbl/ROUTER.cbl',
    liveAnalysis: {{
      path: 'cbl/ROUTER.cbl',
      dynamics: [
        {{ kind: 'dynamic_call', target: 'WS-NEXT-PGM', line: 45, detail: 'CALL WS-NEXT-PGM' }},
      ],
    }},
  }});
  const svgOut = win.ZL_SEQUENCE_VIEW._internal.renderSequenceSvg(model, {{ showDataIo: true }});
  win.ZL_SEQUENCE_VIEW.open({{
    mode: 'program',
    path: 'cbl/ROUTER.cbl',
    liveAnalysis: {{
      path: 'cbl/ROUTER.cbl',
      dynamics: [
        {{ kind: 'dynamic_call', target: 'WS-NEXT-PGM', line: 45, detail: 'CALL WS-NEXT-PGM' }},
      ],
    }},
  }});
  const strip = doc.getElementById('zl-seq-dyn-strip');
  return {{
    dynObserved: model.dynamics?.[0]?.observedTargets || [],
    svgHeight: svgOut.height,
    svgHasHint: svgOut.svg.includes('Prod targets: SUBPGM1, SUBPGM2'),
    svgHasAttr: svgOut.svg.includes('data-observed-targets="SUBPGM1,SUBPGM2"'),
    stripHasHint: Boolean(strip && strip.innerHTML.includes('Prod targets: SUBPGM1, SUBPGM2')),
  }};
}}

console.log(JSON.stringify({{
  withRuntime: runSeq(true),
  withoutRuntime: runSeq(false),
}}));
"""
    )

    out = _node_run(script)
    assert out["withRuntime"]["dynObserved"] == ["SUBPGM1", "SUBPGM2"]
    assert out["withRuntime"]["svgHasHint"] is True
    assert out["withRuntime"]["svgHasAttr"] is True
    assert out["withRuntime"]["stripHasHint"] is True
    assert out["withRuntime"]["svgHeight"] >= out["withoutRuntime"]["svgHeight"] + 24

    assert out["withoutRuntime"]["dynObserved"] == []
    assert out["withoutRuntime"]["svgHasHint"] is False
    assert out["withoutRuntime"]["svgHasAttr"] is False
    assert out["withoutRuntime"]["stripHasHint"] is False


def test_feature_gating_field_impact_slice_and_spec() -> None:
    """Field Impact, Extraction Planner, and Program Spec are gated by codeViewer+live."""
    ctx_js = (SHELL_DIR / "00-context.js").read_text(encoding="utf-8")
    domains_js = (SHELL_DIR / "31-view-domains.js").read_text(encoding="utf-8")
    progs_js = (SHELL_DIR / "32-view-programs.js").read_text(encoding="utf-8")
    intel_js = (LUCILLE_UI / "99c-cobol-intel.js").read_text(encoding="utf-8")

    script = (
        _MINI_DOM_JS
        + "\n"
        + f"""
const CTX_SRC = {json.dumps(ctx_js)};
const DOMAINS_SRC = {json.dumps(domains_js)};
const PROGS_SRC = {json.dumps(progs_js)};
const INTEL_SRC = {json.dumps(intel_js)};

async function runIntelCase(codeViewer, withServer) {{
  const {{ win, doc }} = createDomEnv();
  const requests = [];
  const jumped = [];
  win.FLOORPLAN_FEATURES = {{ codeViewer }};
  win.FLOORPLAN_SERVER = withServer ? {{ token: 'tok-fi', source: true }} : null;
  win.ZL_OPEN_CODE = (path, opts) => jumped.push({{ path, opts }});
  win.Floorplan = {{ h: escHtml, hk: escAttr, graph: {{ files: [], code: {{}} }} }};
  global.fetch = async (url, opts) => {{
    requests.push({{ url, token: opts?.headers?.['X-Floorplan-Token'] }});
    return {{
      ok: true,
      status: 200,
      text: async () => JSON.stringify({{
        field: 'CUST-ID',
        newPic: 'X(20)',
        oldBytes: 10,
        newBytes: 20,
        deltaBytes: 10,
        offsetShifts: [
          {{ field: 'CUST-NAME', record: 'CUST-REC', path: 'cpy/CUST.cpy', line: 14, oldOffset: 10, newOffset: 20, deltaBytes: 10 }},
        ],
        redefinesRisks: [
          {{ severity: 'high', redefinesItem: 'CUST-RAW', targetItem: 'CUST-REC', path: 'cpy/CUST.cpy', line: 22, message: 'CUST-RAW REDEFINES overlaps shifted bytes' }},
        ],
        truncationRisks: [
          {{ severity: 'high', sourceField: 'CUST-ID', targetField: 'WS-KEY', path: 'cbl/PAY01.cbl', line: 88, message: 'MOVE CUST-ID (20B) to WS-KEY (10B)' }},
        ],
        jclRisks: [{{ severity: 'medium', path: 'jcl/NIGHT.jcl', line: 19, message: 'DCB LRECL=80 smaller than 90B record' }}],
        ddlRisks: [{{ severity: 'high', path: 'ddl/CUST.sql', line: 7, message: 'Column CUST_ID CHAR(10) < 20B' }}],
        bmsRisks: [{{ severity: 'medium', path: 'bms/CUSTMAP.bms', line: 31, message: 'BMS field CUSTID LENGTH=10 < 20' }}],
        programs: [
          {{ program: 'PAY01', path: 'cbl/PAY01.cbl', counts: {{ writes: 1, reads: 2, conds: 0, passes: 1 }}, references: [{{ line: 88, role: 'read', op: 'MOVE' }}] }},
        ],
        summary: {{ programsAffected: 1, copybooksAffected: 1, totalRisks: 5, severity: 'critical' }},
      }}),
    }};
  }};

  eval(INTEL_SRC);
  const tipHtml = win.ZL_COBOL_INTEL._internal.renderTooltipHtml(
    {{ name: 'CUST-ID', level: 5, pic: 'X(10)', path: 'cpy/CUST.cpy', line: 8, fromCopybook: true }},
    'cbl/PAY01.cbl',
  );
  await win.ZL_COBOL_INTEL.openDataFlow('CUST-ID', {{ path: 'cbl/PAY01.cbl' }});
  const dfImpactBtn = doc.querySelector('#zl-dataflow-modal [data-act="df-impact-open"]');
  const dfBtnVisible = Boolean(dfImpactBtn && !dfImpactBtn.hidden);

  await win.ZL_COBOL_INTEL.openFieldImpact('CUST-ID', {{ newPic: 'X(20)' }});
  await flushMicrotasks();
  const fiModal = doc.getElementById('zl-field-impact-modal');
  const fiHtml = fiModal ? fiModal.innerHTML : '';
  const fiLabels = fiModal ? fiModal.querySelectorAll('label.zl-fi-lbl').map((el) => el.textContent.trim()) : [];
  const jumpBtn = fiModal?.querySelector('[data-act="fi-jump"]');
  if (jumpBtn && !fiModal.hidden) jumpBtn.click();

  return {{
    tipHasImpactBtn: tipHtml.includes('data-act="tip-impact"'),
    dfBtnVisible,
    fiOpen: Boolean(fiModal && !fiModal.hidden),
    fiTitleOk: fiHtml.includes('Field Change Impact'),
    fiLabels,
    fiHasCheckBtn: fiHtml.includes('Check Impact'),
    requests,
    hasShifts: fiHtml.includes('CUST-NAME') && fiHtml.includes('10B → 20B'),
    hasRedefines: fiHtml.includes('REDEFINES overlaps') && fiHtml.includes('CUST-RAW'),
    hasTrunc: fiHtml.includes('MOVE CUST-ID (20B)'),
    hasMismatches: fiHtml.includes('DCB LRECL=80') && fiHtml.includes('CHAR(10)') && fiHtml.includes('LENGTH=10'),
    hasUsageChips: fiHtml.includes('1 write') && fiHtml.includes('2 reads') && fiHtml.includes('1 passed'),
    noZeroUsageCode: !fiHtml.includes('0C') && !fiHtml.includes('1W / 2R'),
    jumped,
  }};
}}

async function runSliceAndSpecCase(codeViewer, withServer) {{
  const {{ win, doc, main }} = createDomEnv();
  const requests = [];
  win.FLOORPLAN_FEATURES = {{ codeViewer }};
  win.FLOORPLAN_SERVER = withServer ? {{ token: 'tok-ss', source: true }} : null;
  win.Floorplan = {{
    h: escHtml,
    hk: escAttr,
    exists: () => true,
    graph: {{
      project: {{ name: 'BankApp' }},
      nodes: [{{ id: 'area.billing', label: 'Billing', summary: 'Billing subsystem' }}],
      files: [{{ p: 'cbl/BILL01.cbl', name: 'BILL01', l: 'cobol', kind: 'program', d: 'Billing engine', loc: 310, n: 'area.billing' }}],
      links: [],
      routes: [],
      flows: [],
      datasets: [],
      screens: [],
      code: {{}},
    }},
  }};
  global.fetch = async (url, opts) => {{
    requests.push({{ url, token: opts?.headers?.['X-Floorplan-Token'] }});
    if (url.startsWith('/api/slice')) {{
      return {{
        ok: true,
        status: 200,
        text: async () => JSON.stringify({{
          groupBy: url.includes('by=transaction') ? 'transaction' : 'domain',
          summary: {{ totalSlices: 1, ready: 1, moderate: 0, coupled: 0 }},
          slices: [
            {{
              id: 'area.billing',
              name: 'billing',
              label: 'Billing',
              kind: 'domain',
              readinessScore: 84,
              tier: 'ready',
              programs: ['cbl/BILL01.cbl'],
              exclusiveCopybooks: ['cpy/BILL.cpy'],
              sharedCopybooks: [],
              sharedMutableStores: [{{ name: 'ACCTFILE', kind: 'VSAM' }}],
              externalCallers: [],
              externalCallees: [],
              dynamicBoundaries: [],
              metrics: {{ mockCoveragePct: 100 }},
              deductions: [{{ factor: 'sharedStore', points: 16, reason: '1 shared mutable store' }}],
            }},
          ],
          openapi: url.includes('openapi=1')
            ? {{
                openapi: '3.1.0',
                info: {{ title: 'Billing API', version: '1.0.0' }},
                paths: {{
                  '/billing': {{
                    post: {{
                      summary: 'Run billing calculation',
                      requestBody: {{
                        content: {{
                          'application/json': {{
                            schema: {{ properties: {{ acctId: {{ type: 'string' }}, amount: {{ type: 'number' }} }} }},
                          }},
                        }},
                      }},
                    }},
                  }},
                }},
              }}
            : null,
        }}),
      }};
    }}
    if (url.startsWith('/api/spec')) {{
      return {{
        ok: true,
        status: 200,
        text: async () => JSON.stringify({{
          target: 'cbl/BILL01.cbl',
          markdown: '# BILL01 Living Specification\\n\\n## Business Rules\\n| Rule | Action |\\n| --- | --- |\\n| Overdue | Apply fee |\\n\\n- Calculates invoice total.',
          spec: {{}},
        }}),
      }};
    }}
    return {{ ok: false, status: 404, text: async () => '{{}}' }};
  }};

  eval(CTX_SRC);
  win.ZL_SHELL.main = main;
  eval(DOMAINS_SRC);
  eval(PROGS_SRC);

  win.ZL_SHELL.views.domains();
  const sliceToggle = doc.getElementById('zl-slice-toggle-btn');
  let sliceHtml = '';
  let openapiHtml = '';
  let rawPreHiddenInitially = false;
  let rawPreShownAfterToggle = false;
  if (sliceToggle) {{
    sliceToggle.click();
    await flushMicrotasks();
    sliceHtml = doc.getElementById('zl-slice-panel')?.innerHTML || '';
    const txBtn = doc.querySelector('#zl-slice-panel [data-slice-by="transaction"]');
    if (txBtn) {{ txBtn.click(); await flushMicrotasks(); }}
    const oaBtn = doc.querySelector('#zl-slice-panel [data-slice-openapi]');
    if (oaBtn) {{ oaBtn.click(); await flushMicrotasks(); }}
    const panel = doc.getElementById('zl-slice-panel');
    openapiHtml = panel?.innerHTML || '';
    const rawPreBefore = panel?.querySelector('.zl-slice-openapi-pre');
    rawPreHiddenInitially = Boolean(rawPreBefore && rawPreBefore.hidden);
    const rawToggleBtn = panel?.querySelector('[data-slice-toggle-raw]');
    if (rawToggleBtn) {{
      rawToggleBtn.click();
      const rawPreAfter = doc.getElementById('zl-slice-panel')?.querySelector('.zl-slice-openapi-pre');
      rawPreShownAfterToggle = Boolean(rawPreAfter && !rawPreAfter.hidden);
    }}
  }}

  win.ZL_SHELL.renderProgramDetail({{ path: 'cbl/BILL01.cbl', name: 'BILL01', lang: 'COBOL', desc: 'Billing engine', loc: 310 }});
  const specBtn = doc.getElementById('zl-prog-export-spec');
  let specModalHtmlFormatted = '';
  let specModalHtmlMarkdown = '';
  let specModalVisible = false;
  let specFormattedActiveDefault = false;
  let specMarkdownActiveAfterToggle = false;
  if (specBtn) {{
    specBtn.click();
    await flushMicrotasks();
    const m = doc.getElementById('zl-spec-modal');
    specModalVisible = Boolean(m && !m.hidden);
    specModalHtmlFormatted = m ? m.innerHTML : '';
    const fmtBtn = m?.querySelector('#zl-spec-view-formatted');
    const mdBtn = m?.querySelector('#zl-spec-view-markdown');
    specFormattedActiveDefault = Boolean(fmtBtn && fmtBtn.classList.contains('active'));
    if (mdBtn) {{
      mdBtn.click();
      specModalHtmlMarkdown = m ? m.innerHTML : '';
      specMarkdownActiveAfterToggle = Boolean(mdBtn.classList.contains('active'));
    }}
  }}

  return {{
    hasSliceBtn: Boolean(sliceToggle),
    sliceBtnLabel: sliceToggle ? sliceToggle.textContent.trim() : '',
    sliceHasPlannerHeading: sliceHtml.includes('Extraction Planner'),
    sliceHasScore: sliceHtml.includes('84') && sliceHtml.includes('data-tier="ready"') && sliceHtml.includes('>Easy<') && sliceHtml.includes('ACCTFILE'),
    sliceHasDeduction: sliceHtml.includes('-16 pts'),
    openapiRendered: openapiHtml.includes('API Endpoints') && openapiHtml.includes('/billing') && openapiHtml.includes('Billing API') && openapiHtml.includes('Show raw OpenAPI JSON'),
    rawPreHiddenInitially,
    rawPreShownAfterToggle,
    hasSpecBtn: Boolean(specBtn),
    specModalVisible,
    specFormattedActiveDefault,
    specHasFormattedTable: specModalHtmlFormatted.includes('<table class="zl-spec-table">') && specModalHtmlFormatted.includes('BILL01 Living Specification'),
    specMarkdownActiveAfterToggle,
    specHasRawMarkdown: specModalHtmlMarkdown.includes('<pre class="zl-spec-pre"># BILL01 Living Specification'),
    requests,
  }};
}}

(async () => {{
  const intelOn = await runIntelCase(true, true);
  const intelOff = await runIntelCase(false, true);
  const intelOffline = await runIntelCase(true, false);
  const ssOn = await runSliceAndSpecCase(true, true);
  const ssOff = await runSliceAndSpecCase(false, true);
  const ssOffline = await runSliceAndSpecCase(true, false);
  console.log(JSON.stringify({{ intelOn, intelOff, intelOffline, ssOn, ssOff, ssOffline }}));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
    )

    out = _node_run(script)

    # Field Impact enabled
    fi_on = out["intelOn"]
    assert fi_on["tipHasImpactBtn"] is True
    assert fi_on["dfBtnVisible"] is True
    assert fi_on["fiOpen"] is True
    assert fi_on["fiTitleOk"] is True
    assert fi_on["fiLabels"] == ["Field", "New size (PIC)", "Copybook (optional)"]
    assert fi_on["fiHasCheckBtn"] is True
    assert fi_on["hasShifts"] is True
    assert fi_on["hasRedefines"] is True
    assert fi_on["hasTrunc"] is True
    assert fi_on["hasMismatches"] is True
    assert fi_on["hasUsageChips"] is True
    assert fi_on["noZeroUsageCode"] is True
    assert (
        fi_on["requests"][0]["url"] == "/api/field-impact?field=CUST-ID&new_pic=X(20)"
    )
    assert fi_on["requests"][0]["token"] == "tok-fi"
    assert fi_on["jumped"][0]["path"] == "cpy/CUST.cpy"
    assert fi_on["jumped"][0]["opts"]["line"] == 14

    # Field Impact gated off when codeViewer=False or offline
    for fi_dis in (out["intelOff"], out["intelOffline"]):
        assert fi_dis["tipHasImpactBtn"] is False
        assert fi_dis["dfBtnVisible"] is False
        assert fi_dis["fiOpen"] is False
        assert fi_dis["requests"] == []

    # Extraction Planner + Program Spec enabled
    ss_on = out["ssOn"]
    assert ss_on["hasSliceBtn"] is True
    assert "Extraction Planner" in ss_on["sliceBtnLabel"]
    assert ss_on["sliceHasPlannerHeading"] is True
    assert ss_on["sliceHasScore"] is True
    assert ss_on["sliceHasDeduction"] is True
    assert ss_on["openapiRendered"] is True
    assert ss_on["rawPreHiddenInitially"] is True
    assert ss_on["rawPreShownAfterToggle"] is True
    assert ss_on["hasSpecBtn"] is True
    assert ss_on["specModalVisible"] is True
    assert ss_on["specFormattedActiveDefault"] is True
    assert ss_on["specHasFormattedTable"] is True
    assert ss_on["specMarkdownActiveAfterToggle"] is True
    assert ss_on["specHasRawMarkdown"] is True
    urls = [r["url"] for r in ss_on["requests"]]
    assert "/api/slice?by=domain&openapi=0" in urls
    assert "/api/slice?by=transaction&openapi=0" in urls
    assert any("openapi=1" in u for u in urls)
    assert "/api/spec?target=cbl%2FBILL01.cbl&format=markdown" in urls

    # Extraction Planner + Program Spec gated off when codeViewer=False or offline
    for ss_dis in (out["ssOff"], out["ssOffline"]):
        assert ss_dis["hasSliceBtn"] is False
        assert ss_dis["hasSpecBtn"] is False
        assert ss_dis["requests"] == []
