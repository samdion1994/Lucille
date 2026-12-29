const G = window.FLOORPLAN;
// who answers questions and takes "Fix with …" prompts: the CLI the map server runs, else the agent that built the map.
// A map made without an agent session (meta.agent "none", e.g. in CI) and opened without the server names none.
const AGENT_ID = window.FLOORPLAN_SERVER?.engine || window.FLOORPLAN_SERVER?.want || G?.meta.agent;
const AGENT = AGENT_ID === 'codex'
  ? { id: 'codex', name: 'Codex', app: 'Codex', cli: 'Codex', docs: 'https://developers.openai.com/codex',
      signIn: 'Open the Codex app (or run <code>codex login</code> in a terminal) to sign in, then ask again.' }
  : AGENT_ID === 'none'
  ? { id: 'none', name: 'AI', app: 'your AI coding agent', cli: 'the Claude Code CLI or Codex', docs: 'https://github.com/haydenschmitty/floorplan#install',
      signIn: 'Sign in to it in a terminal, then ask again.' }
  : { id: 'claude', name: 'Claude', app: 'Claude Code', cli: 'the Claude Code CLI', docs: 'https://docs.claude.com/en/docs/claude-code/overview',
      signIn: 'Run <code>claude</code> in a terminal once to sign in, then ask again.' };
const Cap = (t) => t[0].toUpperCase() + t.slice(1);
if (!G) { document.body.innerHTML = '<p style="padding:2rem">No data. Run build.mjs.</p>'; throw new Error('Floorplan: no data'); }
// a blueprint: planned from a PRD, so its files don't exist yet (no line counts, nothing to open in an editor)
const PLAN = !!G.meta.blueprint;
// an exported copy (serve.mjs --export, or the Export button): read-only, for people without Claude or Codex
const EXPORTED = G.meta.exported || null;
// set when an exported copy is embedded in a page that takes its "Ask about this" (see askHost)
const HOST_ASK = !!EXPORTED && window.parent !== window && new URLSearchParams(location.hash.slice(1)).get('ask') === 'host';
if (typeof ELK === 'undefined') { document.body.innerHTML = '<p style="padding:2rem">Could not load the ELK layout engine. Rebuild the map with build.mjs.</p>'; throw new Error('Floorplan: ELK not loaded'); }

const NS = 'http://www.w3.org/2000/svg';
const $ = (s) => document.querySelector(s);
const svg = $('#svg'), vp = $('#viewport'), panel = $('#panel');
const elk = new ELK();
const KINDS = ['import', 'http', 'call', 'rpc', 'event', 'queue', 'data', 'config'];
// connection names: plain by default, developer terms when "Show technical detail" is on
const KIND_TECH = { contains: 'Contains', import: 'Imports', http: 'HTTP', call: 'Calls', rpc: 'RPC', event: 'Events', queue: 'Queues', data: 'Data', config: 'Config' };
const KIND_PLAIN = { contains: 'Contains', import: 'Uses', http: 'Web requests', call: 'Calls', rpc: 'Calls', event: 'Events', queue: 'Background jobs', data: 'Reads & writes data', config: 'Settings' };
const KIND_LABEL = new Proxy({}, { get: (_, k) => (technical() ? KIND_TECH : KIND_PLAIN)[k] || k });
let technicalFlag = false;
const technical = () => technicalFlag;
const METHODS = { GET: 1, POST: 1, PUT: 1, PATCH: 1, DELETE: 1, CALL: 1 };
/** Text for HTML, as shown to people (see revealHidden below). */
const h = (s) => esc(revealHidden(s));
/** An id or path for an attribute the page reads back (data-go, data-copy…): exactly as it is, only escaped. */
const hk = (s) => esc(s);
// Text from the code and its descriptions is shown as it really is: characters that are invisible, or that
// reorder the text around them (right-to-left overrides and the like, which can make "invoice[U+202E]txt.js" read as
// something else), are shown as a visible [U+202E] marker. Only what's displayed changes; ids and paths don't.
const INVISIBLE = /[\u00AD\u061C\u115F\u1160\u17B4\u17B5\u180E\u200B\u200E\u200F\u202A-\u202E\u2060-\u2064\u2066-\u206F\u3164\uFEFF\uFFA0\uFFF9-\uFFFB]/g;
const revealHidden = (s) => String(s ?? '').replace(INVISIBLE, (c) => `[U+${c.charCodeAt(0).toString(16).toUpperCase().padStart(4, '0')}]`);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
// ---------- when the browser says no ----------
// A map embedded in a sandboxed frame, opened in a private window or under strict settings may get no storage,
// no clipboard and no new windows. These helpers behave the same either way, and say so plainly when they can't.
// Settings the browser won't save are kept in memory instead, so they still hold until the page is closed;
// store.persistent says whether they will last beyond that.
const store = (() => {
  const mem = new Map(); // JSON text, only for what the browser refused to save
  let persistent = (() => { try { localStorage.getItem('floorplan:panel'); return true; } catch { return false; } })();
  return {
    get(k, d) {
      if (mem.has(k)) { try { return JSON.parse(mem.get(k)) ?? d; } catch { return d; } }
      try { return JSON.parse(localStorage.getItem('floorplan:' + k) ?? localStorage.getItem('show-code:' + k)) ?? d; } catch { return d; }
    },
    set(k, v) {
      try { localStorage.setItem('floorplan:' + k, JSON.stringify(v)); mem.delete(k); } catch { persistent = false; mem.set(k, JSON.stringify(v)); }
    },
    get persistent() { return persistent; },
  };
})();
function selectText(el) { try { const r = document.createRange(); r.selectNodeContents(el); const s = getSelection(); s.removeAllRanges(); s.addRange(r); } catch {} }
// the older way to copy, for browsers that refuse the clipboard API (an embedding page has to allow it) or lack it
function copyByCommand(text) {
  let ok = false;
  const ta = document.createElement('textarea'), was = document.activeElement;
  ta.value = text; ta.setAttribute('readonly', ''); ta.setAttribute('aria-hidden', 'true');
  ta.style.cssText = 'position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;pointer-events:none';
  try { document.body.appendChild(ta); ta.select(); ok = document.execCommand('copy') === true; } catch {}
  ta.remove();
  try { if (was && was !== document.body) was.focus({ preventScroll: true }); } catch {}
  return ok;
}
/** Shows text the browser wouldn't copy, selected so it can be copied by hand: where it already is on screen (`shown`), or in a small window. */
function copyByHand(text, shown) {
  if (shown && shown.isConnected) { selectText(shown); toast('This browser blocked copying. The text is selected, ready to copy.'); return; }
  const m = showModal({ title: 'Copy it yourself', html: `<p>This browser didn’t let the map use the clipboard. The text is selected below, ready to copy.</p><pre>${h(text)}</pre>` });
  selectText(m.el.querySelector('pre'));
}
/** Copies text. Resolves true only when it really was copied; otherwise shows it to copy by hand (unless quiet) and resolves false. */
function copy(text, { select: shown = null, quiet = false } = {}) {
  text = String(text ?? '');
  let p = null;
  try { p = navigator.clipboard?.writeText(text) || null; } catch {}
  const done = p ? Promise.resolve(p).then(() => true, () => copyByCommand(text)) : Promise.resolve(copyByCommand(text));
  return done.then((ok) => { if (!ok && !quiet) copyByHand(text, shown); return ok; });
}
/** An address the browser wouldn't open in a new window, shown to copy and open by hand. */
function showAddress(url) {
  const m = showModal({ title: 'Open this address', html: `<p>This browser didn’t let the map open a new window. Copy the address and open it yourself:</p><pre>${h(url)}</pre>`,
    actions: [{ label: 'Copy address', primary: true, icon: 'copy', keepOpen: true, onClick: () => { copy(url, { select: pre }).then((ok) => { if (ok) toast('Copied'); }); } }] });
  const pre = m.el.querySelector('pre');
  selectText(pre);
}
/** Opens an address in a new window, with no way back to this page. True if it opened; if the browser blocked it, shows the address instead (unless quiet). */
function openWindow(url, { quiet = false } = {}) {
  url = String(url);
  let w = null;
  try { w = window.open('', '_blank'); } catch {}
  if (w) {
    try { w.opener = null; w.location.href = url; return true; } catch { try { w.close(); } catch {} }
  }
  if (!quiet) showAddress(url);
  return false;
}
// ---------- end: when the browser says no ----------
const fmt = (n) => n >= 10000 ? Math.round(n / 1000) + 'k' : n >= 1000 ? (n / 1000).toFixed(1) + 'k' : String(n);
const dirname = (p) => p.includes('/') ? p.slice(0, p.lastIndexOf('/')) : '';
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
function el(tag, attrs = {}, parent) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== undefined && v !== null) e.setAttribute(k, v);
  if (parent) parent.appendChild(e);
  return e;
}

// ---------- icons ----------
const P = {
  ui: '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>',
  tx: '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
  service: '<rect x="3" y="4" width="18" height="7" rx="2"/><rect x="3" y="13" width="18" height="7" rx="2"/><path d="M7 7.5h.01M7 16.5h.01"/>',
  worker: '<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>',
  library: '<path d="M21 8 12 3 3 8v8l9 5 9-5z"/><path d="m3 8 9 5 9-5M12 13v8"/>',
  feature: '<path d="m12 3 9 5-9 5-9-5z"/><path d="m3 13 9 5 9-5"/>',
  data: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5"/><path d="M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/>',
  config: '<path d="M4 6h9M17 6h3M4 12h3M11 12h9M4 18h11M19 18h1"/><circle cx="15" cy="6" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="17" cy="18" r="2"/>',
  test: '<path d="M9 3h6M10 3v6L4.5 19a1.5 1.5 0 0 0 1.3 2h12.4a1.5 1.5 0 0 0 1.3-2L14 9V3"/><path d="M7 15h10"/>',
  script: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3M13 15h4"/>',
  infra: '<path d="M7 18h10a4 4 0 0 0 .5-8 6 6 0 0 0-11.5 1.5A3.5 3.5 0 0 0 7 18z"/>',
  external: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.5 2.7 3.5 5.7 3.5 9s-1 6.3-3.5 9c-2.5-2.7-3.5-5.7-3.5-9s1-6.3 3.5-9z"/>',
  misc: '<circle cx="12" cy="12" r="8" stroke-dasharray="3 3"/>',
  dir: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  cobol: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7.5 4v16M11 9h6.5M11 13h6.5M11 17h4"/>',
  pl1: '<path d="M8 4H6a2 2 0 0 0-2 2v3.5a2 2 0 0 1-2 2 2 2 0 0 1 2 2V17a2 2 0 0 0 2 2h2M16 4h2a2 2 0 0 1 2 2v3.5a2 2 0 0 0 2 2 2 2 0 0 0-2 2V17a2 2 0 0 1-2 2h-2M13.5 7.5l-3 9"/>',
  asm: '<rect x="7" y="7" width="10" height="10" rx="1.5"/><rect x="10" y="10" width="4" height="4" rx=".5"/><path d="M9 3v4M15 3v4M9 17v4M15 17v4M3 9h4M3 15h4M17 9h4M17 15h4"/>',
  rexx: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3M13 15h4"/>',
  jcl: '<circle cx="6" cy="6" r="2"/><circle cx="6" cy="12" r="2"/><circle cx="6" cy="18" r="2"/><path d="M6 8v2M6 14v2M11 6h9M11 12h9M11 18h6"/>',
  proc: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9.5 8 7 16M13.5 8 11 16M15.5 12h2.5"/>',
  copybook: '<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/><path d="M9 7h7M9 11h5"/>',
  bms: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18M7 13h4M13 13h4M7 16.5h10"/>',
  csd: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 9h4m4 0h2M7 15h2m4 0h4"/><circle cx="13" cy="9" r="1.8"/><circle cx="11" cy="15" r="1.8"/>',
  sql: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9.5h18M3 14.5h18M9.5 9.5V20"/>',
  ims: '<rect x="9" y="3" width="6" height="4" rx="1"/><rect x="3" y="16" width="6" height="4" rx="1"/><rect x="15" y="16" width="6" height="4" rx="1"/><path d="M12 7v4.5M6 16v-4.5h12V16"/>',
  psb: '<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M12 7v3M8 13v-3h8v3M8 16h.01M16 16h.01"/>',
  code: '<path d="m8 8-4 4 4 4M16 8l4 4-4 4M13.5 6l-3 12"/>',
  file: '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M10 13l-2 2 2 2M14 13l2 2-2 2"/>',
  module: '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/>',
  function: '<path d="M10 20c2 0 2.5-1.5 3-4l2-9c.5-2.5 1-4 3-4M8 10h8"/>',
  class: '<rect x="4" y="4" width="16" height="16" rx="3"/><path d="M14.5 9.5a3.5 3.5 0 1 0 0 5"/>',
  route: '<path d="M4 12h12M12 6l6 6-6 6"/><path d="M20 5v14"/>',
  in: '<path d="M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4M10 17l5-5-5-5M15 12H3"/>',
  out: '<path d="M7 17 17 7M8 7h9v9"/>',
  open: '<path d="M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
  drill: '<path d="M9 18l6-6-6-6"/>',
  copy: '<rect x="9" y="9" width="12" height="12" rx="3"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/>',
  spark: '<path d="M12 3.5 13.8 9a2 2 0 0 0 1.2 1.2l5.5 1.8-5.5 1.8a2 2 0 0 0-1.2 1.2L12 20.5 10.2 15A2 2 0 0 0 9 13.8L3.5 12 9 10.2A2 2 0 0 0 10.2 9z"/>',
  panel: '<rect x="3" y="4" width="18" height="16" rx="3"/><path d="M15 4v16"/>',
  fit: '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
  home: '<path d="m3 11 9-7 9 7"/><path d="M5 10v10h14V10"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
  x: '<path d="M18 6 6 18M6 6l12 12"/>',
  left: '<path d="m15 18-6-6 6-6"/>',
  right: '<path d="m9 18 6-6-6-6"/>',
};
const icon = (k) => `<svg viewBox="0 0 24 24">${P[k] || P.file}</svg>`;
const iconI = (k) => `<svg class="i" viewBox="0 0 24 24">${P[k] || P.file}</svg>`;
const symIcon = (kind) => (['class', 'interface', 'protocol', 'actor', 'struct', 'type', 'enum', 'record', 'trait', 'object'].includes(kind) ? 'class' : 'function');
