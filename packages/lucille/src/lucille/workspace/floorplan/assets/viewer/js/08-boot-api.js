// ======================= boot =======================
$('#proj-name').textContent = revealHidden(G.project.name);
if (EXPORTED) {
  document.body.classList.add('exported');
  const at = new Date(EXPORTED.at);
  const tag = document.createElement('span');
  tag.className = 'xtag';
  tag.textContent = isNaN(at) ? 'Exported copy' : `Exported ${at.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })}`;
  tag.title = 'A copy of this map to look around in. Asking questions needs Floorplan with Claude Code or Codex, in the codebase itself.';
  $('#proj-name').after(tag);
  // whoever receives a copy can find where it came from
  const made = document.createElement('a');
  made.id = 'madewith'; made.className = 'glass';
  made.href = 'https://github.com/haydenschmitty/floorplan'; made.target = '_blank'; made.rel = 'noopener';
  const logo = $('.brand .mark').cloneNode();
  logo.alt = '';
  const name = document.createElement('b'); name.textContent = 'Floorplan';
  const free = document.createElement('span'); free.className = 'x'; free.textContent = '· free and open source';
  made.append('Made with', logo, name, free);
  $('#stage').appendChild(made);
}
document.title = revealHidden(`${G.project.name} map`);
// Links that open a new window. Where the browser keeps storage they work as they always have. Where it doesn't
// (usually a sandboxed frame, which tends to block new windows too) they go through openWindow, which can tell
// when a window was blocked and shows the address instead of nothing happening. Ctrl-, ⌘-, Shift- and
// middle-clicks are always left to the browser.
document.addEventListener('click', (ev) => {
  if (store.persistent) return;
  const a = ev.target?.closest?.('a[target="_blank"][href]');
  if (!a || ev.defaultPrevented || ev.button !== 0 || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.altKey) return;
  ev.preventDefault();
  openWindow(a.href);
});
$('#btn-up').onclick = up;
// drag the panel's left edge to resize it; the width sticks between visits
const setPanelWidth = (w) => { document.documentElement.style.setProperty('--panel-w', `${clamp(Math.round(w), 300, Math.min(720, innerWidth - 360))}px`); };
setPanelWidth(store.get('panelWidth', 360));
$('#panel-resize').addEventListener('pointerdown', (ev) => {
  ev.preventDefault();
  const handle = ev.currentTarget;
  handle.setPointerCapture(ev.pointerId);
  document.body.classList.add('resizing');
  const move = (e) => setPanelWidth(innerWidth - e.clientX - 16);
  const end = () => {
    document.body.classList.remove('resizing');
    handle.removeEventListener('pointermove', move);
    store.set('panelWidth', $('#panel').offsetWidth);
  };
  handle.addEventListener('pointermove', move);
  handle.addEventListener('pointerup', end, { once: true });
  handle.addEventListener('pointercancel', end, { once: true });
});
$('#panel-resize').addEventListener('dblclick', () => { setPanelWidth(360); store.set('panelWidth', 360); });
// phones: the details open as a sheet and start closed; the choice isn't saved, so it can't close the side panel on a desktop that shares this storage
const phoneQuery = matchMedia('(max-width: 700px)');
const isPhone = () => phoneQuery.matches;
const closeSheet = () => { if (isPhone() && !document.body.classList.contains('no-panel')) setPanel(false); }; // going into or out of a box clears the sheet away so the map shows
svg.addEventListener('click', closeSheet); // tapping empty space puts the sheet away too
// on a phone the warning about connecting an AI tool shows only while someone is using the ask bar: a tap or focus on it shows it, leaving hides it.
// The input may be switched off when nothing is connected, so a tap anywhere on the bar counts. When it appears it is read out once.
const askBox = $('#ask'), askLive = $('#ask-live');
const askOn = (on) => {
  if (askBox.classList.contains('asking') === on) return;
  askBox.classList.toggle('asking', on);
  askLive.textContent = '';
  if (on && isPhone() && !warn.hidden) setTimeout(() => { askLive.textContent = warn.querySelector('span')?.textContent || ''; }, 50);
};
['pointerdown', 'touchstart', 'focusin'].forEach((t) => askBox.addEventListener(t, () => askOn(true), { passive: true }));
window.addEventListener('pointerdown', (ev) => { if (!askBox.contains(ev.target)) askOn(false); }, true);
askBox.addEventListener('focusout', (ev) => { if (!askBox.contains(ev.relatedTarget)) askOn(false); });
window.addEventListener('resize', foldContext); // whether there is more to read depends on the width
// with nothing connected the input is switched off, so on a phone the bar itself takes keyboard focus to show the note
const askForm = $('#ask-form');
const askTab = () => { const on = isPhone() && askInput.disabled && !warn.hidden; if (on) { askForm.tabIndex = 0; askForm.setAttribute('aria-label', 'Ask bar: show why asking is unavailable'); } else { askForm.removeAttribute('tabindex'); askForm.removeAttribute('aria-label'); } };
new MutationObserver(askTab).observe(warn, { attributes: true, attributeFilter: ['hidden'] });
new MutationObserver(askTab).observe(askInput, { attributes: true, attributeFilter: ['disabled'] });
phoneQuery.addEventListener('change', askTab); askTab();
// the sheet is a labelled, non-modal dialog on a phone; keyboard users get focus moved into it and back out when it closes
let keyboardUser = false, sheetReturn = null;
window.addEventListener('keydown', () => { keyboardUser = true; }, true);
window.addEventListener('pointerdown', () => { keyboardUser = false; }, true);
const sheetRole = () => { if (isPhone()) { panel.setAttribute('role', 'dialog'); panel.setAttribute('aria-label', 'Details'); panel.tabIndex = -1; } else { panel.removeAttribute('role'); panel.removeAttribute('aria-label'); panel.removeAttribute('tabindex'); } };
phoneQuery.addEventListener('change', sheetRole); sheetRole();
const setPanel = (on) => {
  const was = !document.body.classList.contains('no-panel'); document.body.classList.toggle('no-panel', !on); $('#btn-panel').setAttribute('aria-expanded', String(on));
  if (!isPhone()) store.set('panel', on);
  if (was !== on && !isPhone()) {
    if (!state.userViewport) fit(true);
    else if (on && typeof state.selected === 'string') bringIntoView(state.selected);
  }
  if (was !== on && isPhone()) {
    if (on && keyboardUser) { sheetReturn = document.activeElement; panel.focus({ preventScroll: true }); }
    else if (!on && sheetReturn) { if (panel.contains(document.activeElement) || document.activeElement === document.body) sheetReturn.focus?.({ preventScroll: true }); sheetReturn = null; }
  }
};
document.body.classList.toggle('no-panel', isPhone() || !store.get('panel', true));
$('#btn-panel').setAttribute('aria-expanded', String(!document.body.classList.contains('no-panel')));
// the top bar can be one or two rows tall: everything under it follows its real height
const headerEl = document.querySelector('header');
const syncHeader = () => document.documentElement.style.setProperty('--hh', headerEl.offsetHeight + 'px');
new ResizeObserver(syncHeader).observe(headerEl); syncHeader(); window.addEventListener('resize', syncHeader);
// on a phone the zoom buttons move into the top row, beside the search icon, and back to the map on a wider screen
const zoomEl = $('#zoom'), zoomHome = zoomEl.parentNode, zoomNext = zoomEl.nextSibling;
const placeZoom = () => { if (isPhone()) headerEl.insertBefore(zoomEl, headerEl.querySelector('.hc')); else zoomHome.insertBefore(zoomEl, zoomNext); syncHeader(); };
phoneQuery.addEventListener('change', placeZoom); placeZoom();
syncZoomHud();
if (!$('#btn-share') && $('#btn-panel')?.parentNode) {
  const shareBtn = document.createElement('button');
  shareBtn.type = 'button';
  shareBtn.id = 'btn-share';
  shareBtn.className = 'btn icon';
  shareBtn.title = 'Copy shareable link';
  shareBtn.setAttribute('aria-label', 'Copy shareable link');
  shareBtn.innerHTML = '<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>';
  shareBtn.onclick = (ev) => { ev.stopPropagation(); copyMapShareUrl(); };
  $('#btn-panel').parentNode.insertBefore(shareBtn, $('#btn-panel'));
  syncHeader();
}
$('#btn-panel').onclick = () => setPanel(document.body.classList.contains('no-panel'));
Object.assign(state.kinds, store.get('kinds', {}));
function navigateCards(dir) {
  const items = state.layout?.children || [];
  if (!items.length) return;
  const curId = typeof state.selected === 'string' ? state.selected : document.activeElement?.closest?.('.node')?.dataset?.id || null;
  const cur = curId ? items.find((c) => c.id === curId) : null;
  let target = null;
  if (!cur) {
    target = items.slice().sort((a, b) => a.x - b.x || a.y - b.y)[0];
  } else {
    const cx = cur.x + cur.width / 2, cy = cur.y + cur.height / 2;
    let bestScore = Infinity;
    for (const c of items) {
      if (c.id === cur.id) continue;
      const dx = (c.x + c.width / 2) - cx, dy = (c.y + c.height / 2) - cy;
      let primary = 0, perp = 0;
      if (dir === 'Right') { if (dx <= 10) continue; primary = dx; perp = Math.abs(dy); }
      else if (dir === 'Left') { if (dx >= -10) continue; primary = -dx; perp = Math.abs(dy); }
      else if (dir === 'Down') { if (dy <= 10) continue; primary = dy; perp = Math.abs(dx); }
      else if (dir === 'Up') { if (dy >= -10) continue; primary = -dy; perp = Math.abs(dx); }
      const score = primary + perp * 2.2;
      if (score < bestScore) { bestScore = score; target = c; }
    }
  }
  if (!target) return;
  select(target.id);
  bringIntoView(target.id);
  state.chipEls?.get(target.id)?.focus?.({ preventScroll: true });
}
function canNavigateMapCards(ev) {
  if (!ctxEl.hidden || fm.classList.contains('open') || legendEl.classList.contains('open')) return false;
  if (!sheet.hidden && !sheet.classList.contains('closing')) return false;
  if (document.querySelector('#zl-code-drawer:not([hidden]), #zl-code-search:not([hidden]), #zl-sequence-modal:not([hidden]), #zl-para-tree-modal:not([hidden]), #zl-dataflow-modal:not([hidden]), #zl-field-impact-modal:not([hidden]), #zl-spec-modal:not([hidden]), #zl-shortcuts-modal:not([hidden]), #zl-lin-overlay')) return false;
  const blocked = '#panel, #ask-sheet, #ask, #ctxmenu, #flowmenu, #legend, #zl-code-drawer';
  const t = ev.target;
  const a = document.activeElement;
  if (t?.closest?.(blocked)) return false;
  if (a && a !== document.body && a !== document.documentElement && !a.closest?.('#stage, #canvas, .node') && a.closest?.(blocked)) return false;
  return true;
}
window.addEventListener('keydown', (ev) => {
  if (pal.classList.contains('open') || ev.target.tagName === 'INPUT') return;
  if (ev.defaultPrevented || document.body.classList.contains('zl-shell-active') || document.documentElement.classList.contains('zl-arch-on') || $('#modal')?.classList.contains('open') || document.getElementById('zl-cmd-palette')?.hidden === false) return;
  if (ev.target && (/^(TEXTAREA|SELECT)$/.test(ev.target.tagName || '') || ev.target.isContentEditable)) return;
  if (ev.key === '/' || (ev.key === 'k' && (ev.metaKey || ev.ctrlKey))) { ev.preventDefault(); openPalette(); }
  else if (ev.key === 'Backspace') { ev.preventDefault(); up(); }
  else if (ev.key === 'Escape') {
    if (!ctxEl.hidden || fm.classList.contains('open') || legendEl.classList.contains('open')) { closeMenu(); fm.classList.remove('open'); legendEl.classList.remove('open'); }
    else if (!sheet.hidden && !sheet.classList.contains('closing')) { sheet.querySelector('[data-act="close"]')?.click(); }
    else if (isPhone() && !document.body.classList.contains('no-panel')) closeSheet(); // on a phone the first Escape puts the details sheet away
    else if (state.flow) stopFlow(); else if (state.selected) select(null); else up();
  }
  else if (ev.key === 'f' || ev.key === 'F') fit(true);
  else if (ev.key === 'p' || ev.key === 'P') $('#btn-panel').click();
  else if (ev.key === 'Enter' && typeof state.selected === 'string' && !ev.target?.closest?.('button, a, [role="button"]')) open(state.selected);
  else if (state.flow && ev.key === 'ArrowRight') $('#fl-next')?.click();
  else if (state.flow && ev.key === 'ArrowLeft') $('#fl-prev')?.click();
  else if (!state.flow && !ev.altKey && !ev.ctrlKey && !ev.metaKey && /^Arrow(Up|Down|Left|Right)$/.test(ev.key) && canNavigateMapCards(ev)) { ev.preventDefault(); navigateCards(ev.key.slice(5)); }
  else if (ev.key === '=' || ev.key === '+') zoomBy(1.2, undefined, undefined, true);
  else if (ev.key === '-') zoomBy(0.83, undefined, undefined, true);
});
// ======================= extension API =======================
// Features in assets/ui/*.js are inlined after this script and talk to the viewer only through
// window.Floorplan. Keep this surface small and stable.
function setTechnical(on) {
  technicalFlag = !!on; store.set('technical', technicalFlag);
  if (technicalFlag !== useTechTree) rebuildModel(technicalFlag);
  else chainCache.clear();
  render({ keepTransform: true, after: renderPanel });
  emit('technical', technicalFlag);
}
function showModal({ title = '', html = '', actions = [] } = {}) {
  const m = $('#modal'), box = m.querySelector('.box');
  box.innerHTML = `<h2>${h(title)}</h2><div class="mb">${html}</div><div class="ma">${actions.map((a, i) => `<button class="btn ${a.primary ? 'primary' : 'soft'}" data-mi="${i}">${a.icon ? iconI(a.icon) : ''}${h(a.label)}</button>`).join('')}<button class="btn" data-close>Close</button></div>`;
  const close = () => m.classList.remove('open');
  box.querySelectorAll('[data-mi]').forEach((b) => b.onclick = () => { const a = actions[+b.dataset.mi]; if (a.onClick?.(close) !== false && !a.keepOpen) close(); });
  box.querySelector('[data-close]').onclick = close;
  m.onmousedown = (ev) => { if (ev.target === m) close(); };
  m.classList.add('open');
  return { close, el: box };
}
$('#modal').addEventListener('keydown', (ev) => {
  const m = $('#modal');
  if (!m.classList.contains('open')) return;
  if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); m.querySelector('[data-close]')?.click(); return; }
  if (ev.key === 'Tab') {
    const focusables = [...m.querySelectorAll('button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])')].filter((el) => !el.hidden && !el.closest('[hidden]'));
    if (!focusables.length) return;
    ev.preventDefault();
    const cur = focusables.indexOf(document.activeElement);
    const next = cur < 0 ? (ev.shiftKey ? focusables.length - 1 : 0) : (cur + (ev.shiftKey ? -1 : 1) + focusables.length) % focusables.length;
    focusables[next]?.focus();
  }
});
let toastTimer = null;
function toast(msg) { const t = $('#toast'); t.textContent = msg; t.classList.add('on'); clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove('on'), 2200); }
function showBoard({ title, question = '', answer = '', items = [], steps = [], edges = [], kind = '', icon: ic = '' }) {
  const clean = (arr) => (arr || []).map((x) => typeof x === 'string' ? { id: x, note: '' } : x).filter((x) => x && Q.exists(String(x.id))).map((x) => ({ id: String(x.id), note: String(x.note || '') }));
  const a = { title: title || 'Board', question, answer, items: clean(items).slice(0, 24), steps: clean(steps), ...(edges.length ? { edges } : {}), followups: [], ...(kind ? { kind } : {}), ...(ic ? { icon: ic } : {}) };
  if (!a.items.length) { toast('Nothing on the map matches that.'); return; }
  state.answer = a; askState.last = a;
  go('q:answer', { force: true });
}
function playFlow({ title = 'Tour', description = '', steps = [], inPlace = false }) {
  const st = steps.map((s) => ({ ref: s.ref || s.id, note: s.note || '', title: s.title || '' })).filter((s) => Q.exists(s.ref) || s.ref === 'root');
  if (!st.length) return;
  state.flow = { f: { id: 'tmp-' + Date.now(), title, description, steps: st }, i: 0, inPlace };
  flowStep();
}
const ext = { sections: { overview: [], item: [] }, listeners: {} };
const custom = { panel: null };
function emit(event, data) { for (const fn of ext.listeners[event] || []) { try { fn(data); } catch (e) { console.error('floorplan extension', e); } } }
window.Floorplan = Object.freeze({
  version: 1,
  graph: G, query: Q, state, agent: AGENT, exported: EXPORTED,
  // model helpers
  info, chain, children: (id) => visibleKids(id), parentOf: (id) => parentOf.get(id), exists: (id) => Q.exists(id),
  files, nodes, routes, colorOf, iconKey,
  // html helpers
  h, hk, revealHidden, icon, iconI, fmt, plural, md,
  // navigation
  go, reveal, select, open, up, backToMap, fit, hasUserViewport, setPanelOpen: (on) => setPanel(!!on), render: (o) => render({ keepTransform: true, ...o }), refreshPanel: () => renderPanel(),
  getShareUrl,
  showBoard, playFlow, startFlow, stopFlow: () => { if (state.flow) stopFlow(); },
  freeArea: () => freeArea(),
  closeMenus: () => { closeMenu(); fm.classList.remove('open'); legendEl.classList.remove('open'); },
  // asking
  addAskContext, ask: (text) => { closeSheet(); askInput.value = text; submitAsk(); }, askEngine: () => askState.engine,
  // a blueprint's Change mode: whether it's available here, and putting a request in the Ask bar to finish and send
  canChange: () => canChange(),
  draftChange(text) {
    if (!canChange()) return false;
    closeSheet(); // on a phone the open details sheet hides the ask bar, so the request would be typed where nobody can see it
    setAskMode('change');
    askInput.value = text;
    askInput.focus();
    askInput.setSelectionRange(text.length, text.length);
    return true;
  },
  // chrome
  addHeaderButton({ id, label = '', icon: ic, svg, title = '', onClick }) {
    const b = document.createElement('button');
    b.className = 'btn' + (label ? '' : ' icon'); if (id) b.id = id; b.title = title || label; if (label) b.setAttribute('aria-label', label);
    b.innerHTML = `${svg ? `<svg class="i" viewBox="0 0 24 24">${svg}</svg>` : ic ? iconI(ic) : ''}${label ? `<span class="bl">${h(label)}</span>` : ''}`;
    b.onclick = (ev) => { ev.stopPropagation(); onClick?.(ev, b); };
    $('#hdr-ext').appendChild(b);
    syncHeader(); // a new button can make the bar a row taller
    return b;
  },
  addPanelSection(where, fn) { (ext.sections[where] ||= []).push(fn); },
  showPanel(html, bind) { custom.panel = { html, bind }; setPanel(true); renderPanel(); },
  closePanel() { custom.panel = null; renderPanel(); },
  modal: showModal, toast, copy: (text, o) => copy(text, o), openWindow: (url, o) => openWindow(url, o), showAddress: (url) => showAddress(url), editorUrl,
  icons: P,
  technical, setTechnical,
  store,
  on(event, fn) { (ext.listeners[event] ||= []).push(fn); },
});
technicalFlag = !!store.get('technical', false);

const init = readHash();
state.container = init.v; state.selected = init.s;
if (init.s && isPhone()) { document.body.classList.remove('no-panel'); $('#btn-panel').setAttribute('aria-expanded', 'true'); } // a shared link to a box opens its details
const fontsReady = document.fonts?.ready ? Promise.race([document.fonts.ready, new Promise((ok) => setTimeout(ok, 1500))]) : Promise.resolve();
fontsReady.then(() => render({ after: () => { renderPanel(); emit('ready', {}); if (PLAN && window.FLOORPLAN_SERVER) showChangeResult(); } }));
