"""Modular floorplan frontend tests: JS syntax checks, window.ZL_UTIL unit
tests in Node, and page.py / viewer_patches.py assembly branch coverage."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.floorplan import page, viewer_patches
from tests.workspace.floorplan._ui_helpers import (
    load_ui_text,
    require_node,
    run_node,
)

_MINIMAL_GRAPH: dict[str, Any] = {
    "project": {"name": "demo"},
    "meta": {},
    "nodes": [],
    "files": [],
    "routes": [],
    "links": [],
    "flows": [],
}


def test_all_modular_ui_and_viewer_js_files_pass_node_syntax_check() -> None:
    node = require_node()
    ui_js = sorted(page.LUCILLE_UI.rglob("*.js"))
    viewer_js = sorted((page.ASSETS / "viewer" / "js").glob("*.js"))
    assert ui_js, "expected Lucille UI JS files"
    assert viewer_js, "expected modular viewer JS files"

    failures: list[str] = []
    for js_file in [*ui_js, *viewer_js]:
        done = subprocess.run(
            [node, "--check", str(js_file)],
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode != 0:
            failures.append(f"{js_file}: {done.stderr.strip()}")
    assert not failures, "\n".join(failures)


def test_zl_util_shared_helpers_in_node() -> None:
    utils_src = load_ui_text("00-shared/01-utils.js")
    script = (
        """
const assert = require('assert');
globalThis.window = {};
"""
        + utils_src
        + """
const U = window.ZL_UTIL;
assert(U && Object.isFrozen(U), 'ZL_UTIL must be frozen');

// breakAtDots: fallback HTML escaping and Window.Floorplan.h delegation
assert.strictEqual(
  U.breakAtDots('A.B<tag>&"x"'),
  'A.<wbr>B&lt;tag&gt;&amp;&quot;x&quot;'
);
window.Floorplan = { h: (s) => `[${s}]` };
assert.strictEqual(U.breakAtDots('X.Y'), '[X.<wbr>Y]');
delete window.Floorplan;

// cssEscape: fallback and native CSS.escape
assert.strictEqual(U.cssEscape('a"b\\\\c'), 'a\\\\"b\\\\\\\\c');
assert.strictEqual(U.cssEscape('id.1:foo[0]'), 'id\\\\.1\\\\:foo\\\\[0\\\\]');
assert.strictEqual(U.cssEscape(null), '');
globalThis.CSS = { escape: (s) => 'ESC:' + s };
assert.strictEqual(U.cssEscape('foo'), 'ESC:foo');
delete globalThis.CSS;

// formatDuration
assert.strictEqual(U.formatDuration(null), '—');
assert.strictEqual(U.formatDuration(NaN), '—');
assert.strictEqual(U.formatDuration(250), '250 ms');
assert.strictEqual(U.formatDuration(1500), '1.5 s');

// formatTime
assert.strictEqual(U.formatTime(''), 'Never');
assert.strictEqual(U.formatTime('not-a-date'), 'not-a-date');
assert(U.formatTime('2026-01-15T10:20:30Z').length > 0);

// formatRelative
assert.strictEqual(U.formatRelative(''), '');
assert.strictEqual(U.formatRelative('invalid'), '');
const now = Date.now();
assert.strictEqual(U.formatRelative(new Date(now - 2000).toISOString()), 'just now');
assert.strictEqual(U.formatRelative(new Date(now - 25000).toISOString()), '25s ago');
assert.strictEqual(U.formatRelative(new Date(now - 5 * 60000).toISOString()), '5m ago');
assert.strictEqual(U.formatRelative(new Date(now - 3 * 3600000).toISOString()), '3h ago');
assert.strictEqual(U.formatRelative(new Date(now - 2 * 86400000).toISOString()), '2d ago');

// trunc
assert.strictEqual(U.trunc('hello', 10), 'hello');
assert.strictEqual(U.trunc('abcdef', 4), 'abc…');
assert.strictEqual(U.trunc(null, 5), '');

// onActivateKey
U.onActivateKey(null, () => {});
let activated = 0;
let stopped = 0;
const keyHandlers = [];
const rowEl = {
  addEventListener(ev, fn) { if (ev === 'keydown') keyHandlers.push(fn); },
};
U.onActivateKey(rowEl, () => { activated += 1; }, { ignoreNested: true, stopPropagation: true });
const fireKey = (ev) => keyHandlers.forEach((fn) => fn(ev));
// ignored key / defaultPrevented / nested button
fireKey({ key: 'a', defaultPrevented: false, preventDefault() {}, stopPropagation() { stopped += 1; } });
fireKey({ key: 'Enter', defaultPrevented: true, preventDefault() {}, stopPropagation() { stopped += 1; } });
fireKey({
  key: 'Enter', defaultPrevented: false,
  target: { closest: () => ({ tagName: 'BUTTON' }) },
  preventDefault() {}, stopPropagation() { stopped += 1; },
});
assert.strictEqual(activated, 0);
// activated on Enter and Space when target is row itself
let prevented = 0;
fireKey({
  key: 'Enter', defaultPrevented: false,
  target: { closest: () => rowEl },
  preventDefault() { prevented += 1; }, stopPropagation() { stopped += 1; },
});
fireKey({
  key: ' ', defaultPrevented: false,
  target: { closest: () => null },
  preventDefault() { prevented += 1; }, stopPropagation() { stopped += 1; },
});
assert.strictEqual(activated, 2);
assert.strictEqual(prevented, 2);
assert.strictEqual(stopped, 2);

// bindDragPan
U.bindDragPan(null);
const scrollListeners = {};
const winListeners = {};
window.addEventListener = (ev, fn) => { (winListeners[ev] ||= []).push(fn); };
window.removeEventListener = (ev, fn) => {
  winListeners[ev] = (winListeners[ev] || []).filter((f) => f !== fn);
};
const classes = new Set();
const scrollEl = {
  scrollLeft: 100, scrollTop: 50,
  classList: { add: (c) => classes.add(c), remove: (c) => classes.delete(c) },
  addEventListener(ev, fn) { (scrollListeners[ev] ||= []).push(fn); },
  removeEventListener(ev, fn) {
    scrollListeners[ev] = (scrollListeners[ev] || []).filter((f) => f !== fn);
  },
};
U.bindDragPan(scrollEl);
// non-left click ignored
scrollListeners.mousedown[0]({ button: 2, clientX: 0, clientY: 0 });
scrollListeners.mousemove[0]({ clientX: 30, clientY: 30, preventDefault() {} });
assert.strictEqual(scrollEl.scrollLeft, 100);
// left drag < 4px does not pan; >= 4px pans and suppresses release click
scrollListeners.mousedown[0]({ button: 0, clientX: 10, clientY: 10 });
scrollListeners.mousemove[0]({ clientX: 11, clientY: 11, preventDefault() {} });
assert(!classes.has('panning'));
scrollListeners.mousemove[0]({ clientX: 30, clientY: 25, preventDefault() {} });
assert(classes.has('panning'));
assert.strictEqual(scrollEl.scrollLeft, 80);
assert.strictEqual(scrollEl.scrollTop, 35);
scrollListeners.mouseup[0]();
assert(!classes.has('panning'));
let clickStopped = false;
assert(scrollListeners.click && scrollListeners.click.length === 1);
scrollListeners.click[0]({ stopPropagation() { clickStopped = true; } });
assert.strictEqual(clickStopped, true);

// downloadBlob & downloadDataUrl
const createdLinks = [];
const revoked = [];
globalThis.URL = {
  createObjectURL: () => 'blob:mock-1',
  revokeObjectURL: (u) => revoked.push(u),
};
globalThis.document = {
  createElement: () => {
    const a = { href: '', download: '', clicked: false, removed: false,
      click() { this.clicked = true; }, remove() { this.removed = true; } };
    createdLinks.push(a);
    return a;
  },
  body: { appendChild() {} },
};
U.downloadBlob({}, 'data.csv', 0);
U.downloadDataUrl('data:image/png;base64,AA==', 'map.png');
assert.strictEqual(createdLinks.length, 2);
assert.strictEqual(createdLinks[0].download, 'data.csv');
assert(createdLinks[0].clicked && createdLinks[0].removed);
assert.strictEqual(createdLinks[1].href, 'data:image/png;base64,AA==');
assert.strictEqual(createdLinks[1].download, 'map.png');

// bindDatalistPicker
U.bindDatalistPicker(null).cancel();
const inputEvs = {};
const inputEl = {
  value: '', isConnected: true,
  addEventListener(ev, fn) { (inputEvs[ev] ||= []).push(fn); },
};
const commits = [];
const filters = [];
const picker = U.bindDatalistPicker(inputEl, {
  delay: 5,
  preventEnterDefault: true,
  onCommit: (v) => commits.push(v),
  onFilter: (v) => filters.push(v),
});
inputEl.value = 'DS.ONE';
inputEvs.input[0]({ inputType: 'insertReplacementText' });
assert.deepStrictEqual(commits, ['DS.ONE']);
let enterPrevented = false;
inputEl.value = 'DS.TWO';
inputEvs.keydown[0]({ key: 'Enter', preventDefault() { enterPrevented = true; } });
assert(enterPrevented);
assert.deepStrictEqual(commits, ['DS.ONE', 'DS.TWO']);
inputEl.value = 'DS.THREE';
inputEvs.change[0]({});
assert.deepStrictEqual(commits, ['DS.ONE', 'DS.TWO', 'DS.THREE']);
inputEl.value = 'TYPED';
inputEvs.input[0]({ inputType: 'insertText' });
picker.cancel();

// async tests: parseJsonResponse, apiFetch, debounced filter, revokeObjectURL
(async () => {
  const okRes = await U.parseJsonResponse({ ok: true, status: 200, text: async () => '{"a":1}' });
  assert.deepStrictEqual(okRes, { ok: true, status: 200, data: { a: 1 }, text: '{"a":1}' });
  const badRes = await U.parseJsonResponse({ ok: false, status: 500, text: async () => 'boom' });
  assert.deepStrictEqual(badRes, { ok: false, status: 500, data: null, text: 'boom' });
  const emptyRes = await U.parseJsonResponse({ ok: true, status: 204, text: async () => '' });
  assert.deepStrictEqual(emptyRes, { ok: true, status: 204, data: null, text: '' });

  // apiFetch without server throws
  await assert.rejects(() => U.apiFetch('/api/test'), /Live server not available/);

  // apiFetch with server sends token + JSON body + handles non-2xx errors
  const calls = [];
  let nextResp = { ok: true, status: 200, text: async () => '{"done":true}' };
  globalThis.fetch = async (url, opts) => {
    calls.push({ url, opts });
    return nextResp;
  };
  window.FLOORPLAN_SERVER = { token: 'secret-tok' };
  const payload = await U.apiFetch('/api/refresh', { method: 'POST', body: { force: true } });
  assert.deepStrictEqual(payload, { done: true });
  assert.strictEqual(calls[0].opts.headers['X-Floorplan-Token'], 'secret-tok');
  assert.strictEqual(calls[0].opts.headers['Content-Type'], 'application/json');
  assert.strictEqual(calls[0].opts.body, '{"force":true}');

  nextResp = { ok: false, status: 409, text: async () => '{"error":"busy"}' };
  await assert.rejects(() => U.apiFetch('/api/refresh'), /busy/);

  nextResp = { ok: false, status: 502, text: async () => '' };
  await assert.rejects(() => U.apiFetch('/api/refresh'), /Request failed \\(502\\)/);

  window.FLOORPLAN_SERVER = {};
  nextResp = { ok: true, status: 200, text: async () => '{"ok":true}' };
  await U.apiFetch('/api/refresh/status');
  assert.strictEqual('X-Floorplan-Token' in calls[calls.length - 1].opts.headers, false);

  // debounced filter triggers when not cancelled
  inputEl.value = 'DEBOUNCED';
  inputEvs.input[0]({ inputType: 'insertText' });
  await new Promise((r) => setTimeout(r, 25));
  assert.deepStrictEqual(filters, ['DEBOUNCED']);
  assert.deepStrictEqual(revoked, ['blob:mock-1']);
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    )
    run_node(script)


def test_viewer_patches_reexports_match_page_module() -> None:
    assert page.UI_SKIP is viewer_patches.UI_SKIP
    assert page.UI_TEXT is viewer_patches.UI_TEXT
    assert page.GLOSSARY is viewer_patches.GLOSSARY
    assert page.VIEWER_TEXT is viewer_patches.VIEWER_TEXT


def test_style_code_and_script_code_escape_closing_tags() -> None:
    assert page.style_code("a { content: '</style></STYLE>'; }") == (
        r"a { content: '<\/style><\/STYLE>'; }"
    )
    assert page.script_code("const x = '</script><!--';") == (
        r"const x = '<\/script>\x3C!--';"
    )
    assert page.script_json({"a": "<>&\u2028\u2029"}) == (
        r'{"a":"\u003c\u003e\u0026\u2028\u2029"}'
    )


def test_page_inlines_recursive_ui_styles_and_scripts_in_deterministic_order() -> None:
    styles = page._ui_styles()
    assert "/* ui/95-shell/styles/10-theme-map.css */" in styles
    assert "/* ui/95-shell/styles/20-shell-chrome.css */" in styles
    assert "/* ui/95-shell/styles/30-views-shared.css */" in styles
    assert "/* ui/95-shell/styles/40-views-specific.css */" in styles
    assert "/* ui/96-crud-impact/00-styles.css */" in styles
    assert "/* ui/97-lineage/00-styles.css */" in styles
    assert "/* ui/97-status-refresh/00-styles.css */" in styles
    assert (
        styles.index("10-theme-map.css")
        < styles.index("20-shell-chrome.css")
        < styles.index("30-views-shared.css")
        < styles.index("40-views-specific.css")
    )
    assert styles.index("95-shell/styles/40-views-specific.css") < styles.index(
        "96-crud-impact/00-styles.css"
    )

    scripts = page._ui_scripts()
    order = [
        "/* ui/05-theme.js */",
        "/* ui/00-shared/01-utils.js */",
        "/* ui/10-modes.js */",
        "/* ui/15-architect.js */",
        "/* ui/16-architect-diagram/00-styles.js */",
        "/* ui/16-architect-diagram/30-controller.js */",
        "/* ui/90-mock.js */",
        "/* ui/95-shell/00-context.js */",
        "/* ui/95-shell/10-map-chrome.js */",
        "/* ui/95-shell/20-chrome.js */",
        "/* ui/95-shell/30-view-home.js */",
        "/* ui/95-shell/90-router.js */",
        "/* ui/96-crud-impact/10-index.js */",
        "/* ui/96-crud-impact/50-impact-view.js */",
        "/* ui/97-lineage/10-graph.js */",
        "/* ui/97-lineage/40-view.js */",
        "/* ui/97-status-refresh/10-store.js */",
        "/* ui/97-status-refresh/20-view.js */",
    ]
    positions = [scripts.index(marker) for marker in order]
    assert positions == sorted(positions), "UI script order regressed"
    assert "/* ui/50-cloud.js */" not in scripts
    assert scripts.count("/* ui/30-screens.js */") == 1
    assert "in place of floorplan's Screens menu" in scripts

    # _ui_source dispatches vendored vs non-vendored paths
    vendored = page._ui_source(page.ASSETS / "ui" / "10-glossary.js")
    assert '"CICS"' in vendored
    non_vendored = page._ui_source(page.LUCILLE_UI / "00-shared" / "01-utils.js")
    assert "window.ZL_UTIL" in non_vendored


def test_render_page_places_ui_styles_before_head_close_with_and_without_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    static_html = page.render_page(_MINIMAL_GRAPH)
    head_end = static_html.index("</head>")
    style_pos = static_html.index("/* ui/95-shell/styles/10-theme-map.css */")
    assert style_pos < head_end
    assert "window.FLOORPLAN_SERVER=" not in static_html

    live_html = page.render_page(_MINIMAL_GRAPH, {"token": "abc", "cli": False})
    live_head_end = live_html.index("</head>")
    assert live_html.index("/* ui/95-shell/styles/10-theme-map.css */") < live_head_end
    assert live_html.index("window.FLOORPLAN_SERVER=") < live_head_end

    # Branch where neither CSS nor server script is injected into </head>
    monkeypatch.setattr(page, "_ui_styles", lambda: "")
    no_inject_html = page.render_page(_MINIMAL_GRAPH)
    assert "/* ui/95-shell/styles/10-theme-map.css */" not in no_inject_html
    assert "</head>" in no_inject_html


def test_inline_viewer_parts_and_missing_charset_guards() -> None:
    plain = "<html><head></head><body>no placeholders</body></html>"
    assert page._inline_viewer_parts(plain) == plain

    expanded = page._inline_viewer_parts(
        "<style>/*__VIEWER_STYLES__*/</style><script>/*__VIEWER_SCRIPT__*/</script>"
    )
    assert "/* viewer/styles/01-tokens.css */" in expanded
    assert "// viewer/js/01-core.js" in expanded
    assert "(() => {\n  'use strict';" in expanded
    assert "if (!window.FLOORPLAN)" in expanded
    assert "return; }" in expanded
    assert "throw new Error('Floorplan:" not in expanded

    # Verify assembled viewer IIFE returns cleanly (no uncaught throw) when data/ELK absent
    script_body = expanded.split("<script>", 1)[1].rsplit("</script>", 1)[0]
    run_node(
        """
const assert = require('assert');
globalThis.window = {};
globalThis.document = { body: { innerHTML: '' } };
"""
        + script_body
        + """
assert(document.body.innerHTML.includes('No data.'));
globalThis.window.FLOORPLAN = { meta: {} };
document.body.innerHTML = '';
"""
        + script_body
        + """
assert(document.body.innerHTML.includes('ELK layout engine'));
"""
    )

    with pytest.raises(ValueError, match="no <meta charset>"):
        page.with_policy("<html></html>")
    with pytest.raises(ValueError, match="no <meta charset>"):
        page.with_notices("<html></html>")


def test_ui_helpers_non_shared_bundle_path() -> None:
    from tests.workspace.floorplan._ui_helpers import bundle_css_paths, bundle_js_paths

    js_only = bundle_js_paths("97-status-refresh", include_shared=False)
    assert [p.name for p in js_only] == ["10-store.js", "20-view.js"]
    css_only = bundle_css_paths("97-status-refresh")
    assert [p.name for p in css_only] == ["00-styles.css"]
    assert Path(js_only[0]).is_file()
