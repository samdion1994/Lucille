// ======================= tooltips =======================
const tip = $('#tooltip');
let tipTimer = null, lastPointer = null;
// a tap also sends mouseenter, so remember whether the last pointer was a finger: hover tooltips are for a mouse
let touching = false;
['pointerdown', 'pointermove'].forEach((t) => window.addEventListener(t, (ev) => { touching = ev.pointerType === 'touch'; }, { capture: true, passive: true }));
function showTip(ev, html) { clearTimeout(tipTimer); if (!html || touching || drag?.moved || !$('#ctxmenu').hidden) return; tip.innerHTML = html; tip.hidden = false; moveTip(ev); }
/** Cards explain themselves after a short hover, so passing over them doesn't flicker tooltips. */
function tipSoon(ev, make) { clearTimeout(tipTimer); lastPointer = ev; tipTimer = setTimeout(() => showTip(lastPointer, make()), 420); }
function moveTip(ev) {
  lastPointer = ev;
  if (tip.hidden) return;
  const r = $('#stage').getBoundingClientRect();
  let x = ev.clientX - r.left + 18, y = ev.clientY - r.top + 18;
  if (x + tip.offsetWidth + 12 > r.width) x = ev.clientX - r.left - tip.offsetWidth - 14;
  if (y + tip.offsetHeight + 12 > r.height) y = ev.clientY - r.top - tip.offsetHeight - 14;
  tip.style.left = Math.max(8, x) + 'px'; tip.style.top = Math.max(8, y) + 'px'; // flipped on a narrow screen, it still stays on it
}
function hideTip() { clearTimeout(tipTimer); tip.hidden = true; }
function endpointsOf(e) {
  const m = new Map();
  for (const l of e.links) for (const [ri] of l.calls || []) if (ri != null) m.set(ri, (m.get(ri) || 0) + 1);
  return [...m.entries()].sort((a, b) => b[1] - a[1]).map(([ri, n]) => ({ r: routes[ri], i: ri, n }));
}
function edgeTip(e) {
  if (e.k === 'contains') return `<div class="tt">${h(nameOf(e.a))} contains ${h(nameOf(e.b))}</div>`;
  const eps = endpointsOf(e);
  const names = [...new Set(e.links.flatMap((l) => l.names || []))];
  const labels = [...new Set(e.links.flatMap((l) => l.labels || []))].filter((x) => !/^[A-Z]+ \//.test(x));
  const desc = e.links.map((l) => l.desc).find(Boolean);
  const meta = eps.length ? eps.slice(0, 4).map((x) => `${x.r.m} ${x.r.p}`).join('\n') + (eps.length > 4 ? `\n+${eps.length - 4} more` : '')
    : names.length ? 'uses ' + names.slice(0, 8).join(', ') + (names.length > 8 ? '…' : '') : labels.slice(0, 4).join('\n');
  return `<div class="tt">${h(nameOf(e.a))} → ${h(nameOf(e.b))}</div><div class="td">${h(KIND_LABEL[e.k])} · ${plural(e.w, 'connection')}${eps.length ? ` · ${plural(eps.length, 'endpoint')}` : ''}</div>${desc ? `<div class="td">${h(desc)}</div>` : ''}${meta ? `<div class="tp">${h(meta)}</div>` : ''}<div class="th"><span><span class="kbd">click</span> details</span><span><span class="kbd">right-click</span> more</span></div>`;
}

// ======================= right-click menus =======================
const ctxEl = $('#ctxmenu');
function openMenu(ev, items) {
  const acts = [];
  ctxEl.innerHTML = items.filter(Boolean).map((it) => {
    if (it === '-') return '<div class="mi-sep"></div>';
    if (it.title) return `<div class="mi-title">${h(it.title)}</div>`;
    acts.push(it.run);
    return `<button class="mi" data-k="${acts.length - 1}">${iconI(it.icon || 'right')}<span>${h(it.label)}</span>${it.hint ? `<span class="hint">${h(it.hint)}</span>` : ''}</button>`;
  }).join('').replace(/^(<div class="mi-sep"><\/div>)+|(<div class="mi-sep"><\/div>)+$/g, '');
  ctxEl.querySelectorAll('.mi').forEach((b) => b.onclick = (e) => { e.stopPropagation(); closeMenu(); acts[+b.dataset.k](); });
  ctxEl.hidden = false;
  const w = ctxEl.offsetWidth, hgt = ctxEl.offsetHeight;
  const x = Math.min(ev.clientX, innerWidth - w - 8), y = Math.min(ev.clientY, innerHeight - hgt - 8);
  ctxEl.style.left = x + 'px'; ctxEl.style.top = y + 'px';
  ctxEl.style.transformOrigin = `${ev.clientX - x}px ${ev.clientY - y}px`;
}
function closeMenu() { ctxEl.hidden = true; }
function itemMenu(id) {
  const real = id.startsWith('x:') ? connEntity(id) : id.startsWith('m:') ? 'f:' + id.slice(2) : id;
  const i = info(real);
  const path = i.type === 'route' ? `${i.r.m} ${i.r.p}` : i.type === 'node' ? (i.n.paths || []).join(' ') : i.path;
  const fileForEditor = i.type === 'file' ? [i.f.p, 1] : i.type === 'route' ? [i.r.f, i.r.l] : i.type === 'symbol' ? [i.f.p, i.s[2]] : null;
  const url = fileForEditor && editorUrl(...fileForEditor);
  return [
    { title: i.name },
    id.startsWith('x:') ? { label: `Go to ${i.name}`, icon: 'right', hint: '2×click', run: () => reveal(real) }
      : drillable(real) && state.container !== real ? { label: 'Open', icon: 'drill', hint: '2×click', run: () => open(real) } : null,
    state.container === 'q:answer' && !id.startsWith('x:') ? { label: 'Show on the map', icon: 'external', run: () => reveal(real) } : null,
    EXPORTED ? (HOST_ASK ? { label: 'Ask about this', icon: 'spark', run: () => askHost([real]) } : null) : { label: 'Ask about this', icon: 'spark', run: () => addAskContext(real) },
    { label: 'Show details', icon: 'panel', run: () => { setPanel(true); if (id.startsWith('x:')) reveal(real); else select(id); } },
    '-',
    path ? { label: i.type === 'route' ? 'Copy endpoint' : 'Copy path', icon: 'copy', run: () => copy(path) } : null,
    { label: 'Copy name', icon: 'copy', run: () => copy(i.name) },
    url ? { label: 'Open in editor', icon: 'open', run: () => { location.href = url; } } : null,
  ];
}
function edgeMenu(e) {
  const ep = (x) => x.startsWith('x:') ? connEntity(x) : x.startsWith('m:') ? 'f:' + x.slice(2) : x;
  return [
    { title: `${nameOf(e.a)} → ${nameOf(e.b)}` },
    EXPORTED ? (HOST_ASK ? { label: 'Ask about this connection', icon: 'spark', run: () => askHost([ep(e.a), ep(e.b)]) } : null) : { label: 'Ask about this connection', icon: 'spark', run: () => { addAskContext(ep(e.a)); addAskContext(ep(e.b)); } },
    { label: 'Show details', icon: 'panel', run: () => { setPanel(true); select({ edge: e.id }); } },
    '-',
    { label: `Go to ${nameOf(e.a)}`, icon: 'left', run: () => reveal(ep(e.a)) },
    { label: `Go to ${nameOf(e.b)}`, icon: 'right', run: () => reveal(ep(e.b)) },
  ];
}
function canvasMenu() {
  return [
    { label: 'Fit to screen', icon: 'fit', hint: 'F', run: () => fit(true) },
    { label: 'Copy link to view', icon: 'copy', run: copyMapShareUrl },
    state.container !== 'root' ? { label: 'Up one level', icon: 'left', hint: '⌫', run: up } : null,
    state.container !== 'root' ? { label: 'Back to overview', icon: 'home', run: () => go('root', { forceRoot: true }) } : null,
    '-',
    { label: 'Search', icon: 'search', hint: '/', run: openPalette },
    EXPORTED ? (HOST_ASK ? { label: 'Ask about this view', icon: 'spark', run: () => askHost(state.container !== 'root' && state.container !== 'q:answer' ? [state.container] : []) } : null) : { label: 'Ask about this view', icon: 'spark', run: () => { if (state.container !== 'root' && state.container !== 'q:answer') addAskContext(state.container); askInput.focus(); } },
  ];
}
// An exported copy shown inside another page has no Ask bar of its own, but the page around it may have one. That
// page opts in by opening the map with `ask=host` in the address's hash; then "Ask about this" sends the chosen
// items (ids and names only) to it as a `floorplan:ask` message. Without the flag, an exported copy sends nothing.
function askHost(ids) {
  const items = ids.filter((id) => Q.exists(id)).map((id) => ({ id, name: info(id).name }));
  window.parent.postMessage({ type: 'floorplan:ask', items }, '*');
  toast(items.length ? `Asking about ${items.map((x) => x.name).join(' and ')}` : 'Ask about this view');
}
svg.addEventListener('contextmenu', (ev) => { ev.preventDefault(); hideTip(); openMenu(ev, canvasMenu()); });
window.addEventListener('pointerdown', (ev) => { if (!ctxEl.hidden && !ctxEl.contains(ev.target)) closeMenu(); }, true);
window.addEventListener('blur', closeMenu);

// ======================= pan / zoom =======================
const prefersReducedMotion = () => typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches;
let camRaf = 0, inertiaRaf = 0, renderRaf = 0, camTarget = null, fadeTimer = 0;

function cancelCamera() {
  if (camRaf) { cancelAnimationFrame(camRaf); camRaf = 0; }
  if (inertiaRaf) { cancelAnimationFrame(inertiaRaf); inertiaRaf = 0; }
  camTarget = null;
  vp.classList.remove('anim', 'moving');
}
let lastZoomPct = null, lastUserViewport = null;
function ensureZoomPctEl() {
  let el = $('#z-pct');
  const z = $('#zoom');
  if (!el && z) {
    el = document.createElement('button');
    el.type = 'button';
    el.id = 'z-pct';
    el.className = 'z-pct';
    el.textContent = '100%';
    el.title = 'Fit map to view (F)';
    el.setAttribute('aria-label', 'Zoom 100%, fit map to view');
    el.onclick = () => fit(true);
    const zFit = $('#z-fit');
    if (zFit && zFit.parentNode === z) z.insertBefore(el, zFit.nextSibling);
    else z.appendChild(el);
  }
  return el;
}
function syncZoomHud() {
  const pct = Math.max(1, Math.round((Number(state.t?.k) || 1) * 100));
  const modified = Boolean(state.userViewport);
  const pctChanged = pct !== lastZoomPct;
  const modChanged = modified !== lastUserViewport;
  if (!pctChanged && !modChanged) return;
  const pctEl = ensureZoomPctEl();
  if (pctEl) {
    if (pctChanged) pctEl.textContent = pct + '%';
    if (modChanged) {
      pctEl.classList.toggle('is-modified', modified);
      pctEl.title = modified ? 'Reset view (F)' : 'Fit map to view (F)';
    }
    pctEl.setAttribute('aria-label', modified ? `Zoom ${pct}%, reset view` : `Zoom ${pct}%, fit map to view`);
  }
  const fitEl = $('#z-fit');
  if (fitEl && modChanged) {
    fitEl.classList.toggle('is-modified', modified);
    const label = modified ? 'Reset view (F)' : 'Fit map to view (F)';
    fitEl.title = label;
    fitEl.setAttribute('aria-label', label);
  }
  lastZoomPct = pct;
  lastUserViewport = modified;
}
function applyTransform() {
  const { x, y, k } = state.t;
  vp.style.transform = `translate(${x}px,${y}px) scale(${k})`;
  svg.classList.toggle('lod-low', k < 0.42);
  svg.classList.toggle('lod-mid', k >= 0.42 && k < 0.65);
  syncZoomHud();
}
function scheduleTransform() {
  if (renderRaf) return;
  renderRaf = requestAnimationFrame(() => { renderRaf = 0; applyTransform(); });
}
const stageRect = () => svg.getBoundingClientRect();
function saveViewport(container = state.container) {
  if (!container || container.startsWith('q:') || !state.layout) return;
  const cur = camTarget || state.t;
  state.viewports.set(container, { x: cur.x, y: cur.y, k: cur.k, userViewport: !!state.userViewport });
}
function markUserViewport() {
  state.userViewport = true;
  syncZoomHud();
  saveViewport();
}
function hasUserViewport() {
  return Boolean(state.userViewport);
}
function setT(t, animate, duration = 300, save = true) {
  cancelCamera();
  if (renderRaf) { cancelAnimationFrame(renderRaf); renderRaf = 0; }
  const curK = Number.isFinite(state.t?.k) && state.t.k > 0 ? state.t.k : 1;
  const k = Number.isFinite(t?.k) && t.k > 0 ? clamp(t.k, 0.08, 2.5) : curK;
  const x = Number.isFinite(t?.x) ? t.x : (Number.isFinite(state.t?.x) ? state.t.x : 0);
  const y = Number.isFinite(t?.y) ? t.y : (Number.isFinite(state.t?.y) ? state.t.y : 0);
  const to = { x, y, k };
  if (!animate || prefersReducedMotion() || typeof requestAnimationFrame !== 'function') {
    state.t = to;
    applyTransform();
    return;
  }
  const from = {
    x: Number.isFinite(state.t?.x) ? state.t.x : to.x,
    y: Number.isFinite(state.t?.y) ? state.t.y : to.y,
    k: curK,
  };
  if (Math.abs(from.x - to.x) < 0.5 && Math.abs(from.y - to.y) < 0.5 && Math.abs(from.k - to.k) < 0.0005) {
    state.t = to;
    applyTransform();
    return;
  }
  camTarget = to;
  const targetContainer = state.container;
  vp.classList.add('moving');
  const start = performance.now();
  const dur = clamp(duration, 120, 420);
  const step = (now) => {
    const p = Math.min(1, Math.max(0, (now - start) / dur));
    const e = 1 - Math.pow(1 - p, 3); // cubic-out
    state.t = {
      x: from.x + (to.x - from.x) * e,
      y: from.y + (to.y - from.y) * e,
      k: from.k + (to.k - from.k) * e,
    };
    applyTransform();
    if (p < 1) {
      camRaf = requestAnimationFrame(step);
    } else {
      camRaf = 0;
      camTarget = null;
      vp.classList.remove('moving');
      if (save && state.container === targetContainer) saveViewport(targetContainer);
    }
  };
  camRaf = requestAnimationFrame(step);
}
/** The canvas area not covered by the header, context title, details panel and ask bar. */
function freeArea() {
  const r = stageRect();
  const open = !document.body.classList.contains('no-panel');
  const sheet = isPhone(); // on a phone the details panel is a sheet at the bottom, not a column at the side
  const panelW = open && !sheet ? $('#panel').offsetWidth + 32 : 0;
  // the whole heading is kept clear (a long description used to run over the boxes), but never more than 45% of the map
  const top = ($('header').offsetHeight || 64) + 8 + Math.min(r.height * 0.45, $('#context').offsetHeight + 8);
  const askSheetEl = $('#ask-sheet');
  const closingSheetH = askSheetEl && !askSheetEl.hidden && askSheetEl.classList.contains('closing')
    ? askSheetEl.offsetHeight + 10
    : 0;
  const askH = Math.max(0, ($('#ask')?.offsetHeight || 0) - closingSheetH);
  const bottom = open && sheet ? $('#panel').offsetHeight + 24 : askH + 36;
  return { x: 16, y: top, w: Math.max(200, r.width - panelW - 32), h: Math.max(140, r.height - top - bottom) };
}
function computeFitTransform() {
  const b = state.bounds; if (!b) return null;
  const a = freeArea();
  const k = Math.min(a.w / (b.w + 40), a.h / (b.h + 20), 1.1);
  return { k, x: a.x + (a.w - b.w * k) / 2 - b.x * k, y: a.y + Math.max(0, (a.h - b.h * k) / 2) - b.y * k };
}
function fit(animate) {
  const t = computeFitTransform(); if (!t) return;
  state.userViewport = false;
  syncZoomHud();
  setT(t, animate, 320);
  saveViewport();
}
function zoomBy(f, cx, cy, animate = true, duration = 220) {
  if (!Number.isFinite(f) || f <= 0) return;
  const r = stageRect();
  cx ??= r.width / 2; cy ??= r.height / 2;
  const base = camTarget || state.t;
  const baseK = Number.isFinite(base.k) && base.k > 0 ? base.k : 1;
  const k = clamp(baseK * f, 0.08, 2.5);
  const next = { k, x: cx - (cx - base.x) * (k / baseK), y: cy - (cy - base.y) * (k / baseK) };
  state.userViewport = true;
  syncZoomHud();
  if (animate) {
    setT(next, true, duration);
  } else {
    cancelCamera();
    state.t = next;
    scheduleTransform();
    saveViewport();
  }
}
// wheel/pinch zooms around the cursor; two-finger trackpad scroll pans
svg.addEventListener('wheel', (ev) => {
  ev.preventDefault();
  const r = stageRect();
  const trackpadPan = !ev.ctrlKey && ev.deltaMode === 0 && (Math.abs(ev.deltaX) > 0 || Math.abs(ev.deltaY) < 40);
  if (trackpadPan) {
    cancelCamera();
    state.t = { ...state.t, x: state.t.x - ev.deltaX, y: state.t.y - ev.deltaY };
    markUserViewport();
    scheduleTransform();
  } else {
    const cx = ev.clientX - r.left, cy = ev.clientY - r.top;
    const factor = Math.exp(-ev.deltaY * (ev.ctrlKey ? 0.01 : 0.0018));
    const discreteWheel = !ev.ctrlKey && (ev.deltaMode !== 0 || Math.abs(ev.deltaY) >= 80);
    zoomBy(factor, cx, cy, discreteWheel, 150);
  }
}, { passive: false });
let drag = null;
const fingers = new Map(); let pinch = null; // touch only: the fingers on the map, and the pinch they make
let swallowClick = false; // touch screens don't reliably send a click after a drag or pinch, so a flag (cleared at the next touch) stops the end of a gesture selecting a box
let dragClickSuppress = null, dragClickTimer = 0;
function clearDragClickSuppress() {
  if (dragClickTimer) { clearTimeout(dragClickTimer); dragClickTimer = 0; }
  if (dragClickSuppress) { svg.removeEventListener('click', dragClickSuppress, { capture: true }); dragClickSuppress = null; }
}
svg.addEventListener('click', (e) => { if (swallowClick) { swallowClick = false; e.stopPropagation(); } }, true);
svg.addEventListener('pointerdown', (ev) => {
  if (ev.button !== 0) return;
  cancelCamera();
  if (ev.pointerType === 'touch') {
    if (fingers.size >= 2) return; // a third finger is ignored
    fingers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY }); swallowClick = false;
    if (fingers.size === 2) { if (drag?.moved) swallowClick = true; drag = null; svg.classList.remove('panning'); vp.classList.remove('moving'); hideTip(); pinch = { ...pinchNow(), t: { ...state.t }, moved: false }; return; }
  }
  const now = performance.now();
  drag = { id: ev.pointerId, x: ev.clientX, y: ev.clientY, tx: state.t.x, ty: state.t.y, moved: false, lx: ev.clientX, ly: ev.clientY, lt: now, vx: 0, vy: 0 };
});
window.addEventListener('pointermove', (ev) => {
  if (!drag || ev.pointerId !== drag.id) return; // only the finger that started the drag moves the map
  const dx = ev.clientX - drag.x, dy = ev.clientY - drag.y;
  if (!drag.moved && Math.hypot(dx, dy) < 4) return;
  const now = performance.now();
  const dt = Math.max(1, now - drag.lt);
  if (dt < 120) {
    const ivx = (ev.clientX - drag.lx) / dt, ivy = (ev.clientY - drag.ly) / dt;
    drag.vx = drag.vx * 0.45 + ivx * 0.55;
    drag.vy = drag.vy * 0.45 + ivy * 0.55;
  } else {
    drag.vx = 0; drag.vy = 0;
  }
  drag.lx = ev.clientX; drag.ly = ev.clientY; drag.lt = now;
  drag.moved = true; svg.classList.add('panning'); vp.classList.add('moving'); hideTip();
  state.t = { ...state.t, x: drag.tx + dx, y: drag.ty + dy };
  markUserViewport();
  scheduleTransform();
});
function startInertia(vx, vy) {
  if (prefersReducedMotion() || typeof requestAnimationFrame !== 'function') return;
  let last = performance.now();
  let cvx = clamp(vx, -2.4, 2.4), cvy = clamp(vy, -2.4, 2.4);
  vp.classList.add('moving');
  const step = (now) => {
    const dt = Math.min(34, Math.max(1, now - last));
    last = now;
    const decay = Math.pow(0.91, dt / 16.67);
    cvx *= decay; cvy *= decay;
    if (Math.hypot(cvx, cvy) < 0.03) {
      inertiaRaf = 0;
      vp.classList.remove('moving');
      saveViewport();
      return;
    }
    state.t = { ...state.t, x: state.t.x + cvx * dt, y: state.t.y + cvy * dt };
    applyTransform();
    inertiaRaf = requestAnimationFrame(step);
  };
  inertiaRaf = requestAnimationFrame(step);
}
const endDrag = (ev) => {
  if (!drag || ev.pointerId !== drag.id) return;
  const d = drag;
  if (d.moved) {
    if (ev.pointerType === 'touch') {
      swallowClick = true;
    } else {
      clearDragClickSuppress();
      dragClickSuppress = (e) => { e.stopPropagation(); clearDragClickSuppress(); };
      svg.addEventListener('click', dragClickSuppress, { capture: true });
      dragClickTimer = setTimeout(clearDragClickSuppress, 0);
    }
  }
  drag = null; svg.classList.remove('panning'); vp.classList.remove('moving');
  if (d.moved && ev.type === 'pointerup' && performance.now() - d.lt < 75 && Math.hypot(d.vx, d.vy) > 0.16) {
    startInertia(d.vx, d.vy);
  } else if (d.moved) {
    saveViewport();
  }
};
window.addEventListener('pointerup', endDrag);
window.addEventListener('pointercancel', endDrag); // the browser took the touch over: end the drag instead of leaving it stuck
svg.addEventListener('click', () => select(null));
// two fingers: pinch zooms around the point between them, and moving both together pans (one finger still drags)
const pinchNow = () => { const [a, b] = [...fingers.values()]; return { d: Math.max(1, Math.hypot(a.x - b.x, a.y - b.y)), x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }; };
window.addEventListener('pointermove', (ev) => {
  if (!fingers.has(ev.pointerId)) return;
  fingers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
  if (!pinch || fingers.size !== 2) return;
  const now = pinchNow(), r = stageRect(), t0 = pinch.t;
  const k0 = Number.isFinite(t0.k) && t0.k > 0 ? t0.k : 1;
  const k = clamp(k0 * now.d / pinch.d, 0.08, 2.5), f = k / k0;
  pinch.moved = true;
  state.t = { k, x: (now.x - r.left) - ((pinch.x - r.left) - t0.x) * f, y: (now.y - r.top) - ((pinch.y - r.top) - t0.y) * f };
  markUserViewport();
  scheduleTransform();
});
const liftFinger = (ev) => {
  if (!fingers.delete(ev.pointerId)) return;
  if (pinch?.moved) { swallowClick = true; saveViewport(); } // lifting a finger after a pinch isn't a tap
  if (fingers.size < 2) { pinch = null; vp.classList.remove('moving'); }
};
window.addEventListener('pointerup', liftFinger);
window.addEventListener('pointercancel', liftFinger);
// on a touch device the browser's address bar sliding in and out resizes the window by a few pixels, mid-gesture: that must not re-fit the map
let lastWidth = innerWidth, resizeTimer = 0;
window.addEventListener('resize', () => {
  const heightOnly = innerWidth === lastWidth; lastWidth = innerWidth;
  if (matchMedia('(pointer: coarse)').matches && (heightOnly || drag || pinch)) return;
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {
    resizeTimer = 0;
    if (!state.userViewport) fit(false);
  }, 80);
});
$('#z-in').onclick = () => zoomBy(1.25, undefined, undefined, true);
$('#z-out').onclick = () => zoomBy(0.8, undefined, undefined, true);
$('#z-fit').onclick = () => fit(true);

// ======================= navigation =======================
function setHash(container, sel) {
  if (container.startsWith('q:')) return; // answer views are transient
  const p = new URLSearchParams();
  // a page embedding the map can say tour=0 or ask=host; keep them while moving around
  const kept = new URLSearchParams(location.hash.slice(1));
  for (const key of ['tour', 'ask']) if (kept.get(key) !== null) p.set(key, kept.get(key));
  if (container !== 'root') p.set('v', container);
  if (sel && typeof sel === 'string') p.set('s', sel);
  const s = p.toString();
  try { if (location.hash.slice(1) !== s) history.pushState(null, '', s ? '#' + s : location.pathname + location.search); } catch {}
}
function getShareUrl() {
  const base = String(location.href || '').split('#')[0];
  let container = state.container || 'root';
  let sel = typeof state.selected === 'string' ? state.selected : null;
  if (container.startsWith('q:')) {
    const prev = state.prevMap;
    container = prev && (prev.container === 'root' || parentOf.has(prev.container)) ? prev.container : 'root';
    sel = prev && typeof prev.selected === 'string' ? prev.selected : null;
  }
  const p = new URLSearchParams();
  const kept = new URLSearchParams(String(location.hash || '').slice(1));
  for (const key of ['tour', 'ask']) if (kept.get(key) !== null) p.set(key, kept.get(key));
  if (container === 'root' && !sel) {
    p.set('view', 'map');
  } else {
    if (container !== 'root') p.set('v', container);
    if (sel) p.set('s', sel);
  }
  if (kept.get('code')) {
    p.set('code', kept.get('code'));
    if (kept.get('line')) p.set('line', kept.get('line'));
    if (kept.get('end')) p.set('end', kept.get('end'));
  }
  const s = p.toString();
  return s ? `${base}#${s}` : base;
}
function copyMapShareUrl() {
  if (typeof window.ZL_SHELL?.copyShareLink === 'function') {
    window.ZL_SHELL.copyShareLink();
    return;
  }
  copy(getShareUrl()).then((ok) => { if (ok) toast('Link copied to clipboard'); });
}
function readHash() {
  const p = new URLSearchParams(location.hash.slice(1));
  let v = p.get('v') || p.get('c') || 'root', s = p.get('s');
  if (v !== 'root' && !parentOf.has(v)) v = 'root';
  if (s && !parentOf.has(s) && !s.startsWith('x:') && !s.startsWith('m:')) s = null;
  return { v, s };
}
window.addEventListener('popstate', () => { const { v, s } = readHash(); go(v, { select: s, push: false }); });

function backToMap() {
  if (state.flow) stopFlow();
  const prev = state.prevMap;
  state.prevMap = null;
  if (prev && (prev.container === 'root' || parentOf.has(prev.container))) {
    return go(prev.container, { select: prev.selected, restore: true, zoomOut: true });
  }
  return go('root', { forceRoot: true, restore: true, zoomOut: true });
}

let goSeq = 0;
async function go(container, opts = {}) {
  const seq = ++goSeq;
  let { select: sel = null, push = true, zoomFrom = null, zoomOut = false, after, force = false, forceRoot = false, restore = false, skipFit = false } = opts;
  hideTip();
  custom.panel = null;
  const fromContainer = state.container;
  // Leaving an ad-hoc answer/impact/screen board via "Back to map" returns to the prior container & viewport
  if (fromContainer === 'q:answer' && container === 'root' && !forceRoot && !('select' in opts) && state.prevMap) {
    const prev = state.prevMap;
    state.prevMap = null;
    if (prev.container === 'root' || parentOf.has(prev.container)) {
      container = prev.container;
      sel = prev.selected;
      restore = true;
      zoomOut = true;
    }
  }
  if (container === 'q:answer' && fromContainer && !fromContainer.startsWith('q:')) {
    state.prevMap = { container: fromContainer, selected: state.selected };
  }
  if (fromContainer && !fromContainer.startsWith('q:')) saveViewport(fromContainer);
  const changed = container !== fromContainer;
  state.container = container; state.selected = sel;
  if (push) setHash(container, sel);
  if (!changed && state.layout && state.view?.container === container && !force) {
    clearTimeout(fadeTimer);
    vp.classList.remove('fade');
    vp.style.opacity = '1';
    applySelection();
    renderPanel();
    if (after) after();
    return;
  }
  const reduced = prefersReducedMotion();
  const c = zoomFrom && state.layout?.children.find((x) => x.id === zoomFrom);
  clearTimeout(fadeTimer);
  if (c && !reduced) {
    const r = stageRect();
    if (r.width > 0 && r.height > 0 && c.width > 0 && c.height > 0) {
      const k = clamp(Math.min(r.width / c.width, r.height / c.height) * 0.6, 0.08, 2.5);
      setT({ k, x: r.width / 2 - (c.x + c.width / 2) * k, y: r.height / 2 - (c.y + c.height / 2) * k }, true, 220, false);
      vp.classList.add('fade');
      vp.style.opacity = '0';
      await new Promise((ok) => setTimeout(ok, 190));
      if (seq !== goSeq) return;
    }
  } else if (zoomOut && state.layout && !reduced) {
    const r = stageRect();
    if (r.width > 0 && r.height > 0) {
      const cx = r.width / 2, cy = r.height / 2;
      const baseK = Number.isFinite(state.t?.k) && state.t.k > 0 ? state.t.k : 1;
      const k = clamp(baseK * 0.88, 0.08, 2.5);
      setT({ k, x: cx - (cx - state.t.x) * (k / baseK), y: cy - (cy - state.t.y) * (k / baseK) }, true, 170, false);
      vp.classList.add('fade');
      vp.style.opacity = '0';
      await new Promise((ok) => setTimeout(ok, 150));
      if (seq !== goSeq) return;
    }
  }
  cancelCamera();
  vp.classList.remove('fade');
  if (!reduced) vp.style.opacity = '0';
  const saved = !force && !skipFit && (restore || !zoomFrom) ? state.viewports.get(container) : null;
  const useSaved = Boolean(saved && saved.userViewport);
  state.userViewport = useSaved;
  syncZoomHud();
  await render({
    skipFit: skipFit || useSaved,
    restoreTransform: useSaved ? { x: saved.x, y: saved.y, k: saved.k } : null,
    animateRestore: false,
    after: () => {
      if (seq !== goSeq) return;
      if (!reduced) {
        vp.classList.add('fade');
        requestAnimationFrame(() => { if (seq === goSeq) vp.style.opacity = '1'; });
        fadeTimer = setTimeout(() => vp.classList.remove('fade'), 260);
      } else {
        vp.style.opacity = '1';
      }
      renderPanel();
      if (after) after();
    },
  });
}
function open(item) {
  if (item.startsWith('x:')) { reveal(connEntity(item)); return; }
  if (item.startsWith('m:')) return;
  if (item.startsWith('f:') && files.get(item.slice(2))?.kind === 'bms' && window.FloorplanScreens?.openScreenFlow?.(item)) return;
  if (item.startsWith('n:tx.') && !drillable(item)) {
    const n = nodes.get(item.slice(2));
    const file = n?.summary?.split(' · ')[1];
    if (file && window.FloorplanScreens?.openScreenFlow?.('f:' + file)) return;
  }
  if (state.container === 'q:answer' && !drillable(item)) { reveal(item); return; }
  if (!drillable(item)) { select(item); return; }
  closeSheet();
  go(item, { zoomFrom: item });
}
function up() {
  if (state.container === 'root') return;
  closeSheet();
  if (state.container === 'q:answer') { backToMap(); return; }
  const from = state.container;
  go(parentOf.get(from) || 'root', { select: from, restore: true, zoomOut: true });
}
function reveal(item) {
  if (item === 'root') return go('root', { forceRoot: true });
  const container = parentOf.get(item) || 'root';
  const same = container === state.container && !!state.layout && state.view?.container === container;
  const focusItem = () => {
    const g = state.chipEls.get(item);
    if (g) { g.classList.remove('flash'); void g.getBBox(); g.classList.add('flash'); }
    const hasTarget = Boolean(state.layout?.children.find((x) => x.id === item));
    if (!same) {
      // Initialize to the destination container's fit transform before gliding (or snapping) to the target card
      const ft = computeFitTransform();
      if (ft) { state.t = ft; applyTransform(); }
    }
    if (hasTarget) centerOn(item, true);
    else if (!same) fit(false);
  };
  go(container, { select: item, skipFit: !same, after: focusItem });
}
/** Moves the map just far enough that a box isn't hidden behind the top bar or the sheet; the zoom and everything else stay as they are. */
function bringIntoView(item) {
  const c = state.layout?.children.find((x) => x.id === item); if (!c) return;
  const a = freeArea(), { k, x, y } = camTarget || state.t;
  const box = { l: c.x * k + x, t: c.y * k + y, w: c.width * k, h: c.height * k };
  let dx = 0, dy = 0;
  if (box.l + box.w > a.x + a.w) dx = a.x + a.w - (box.l + box.w);
  if (box.l + dx < a.x) dx = a.x - box.l;
  if (box.t + box.h > a.y + a.h) dy = a.y + a.h - (box.t + box.h);
  if (box.t + dy < a.y) dy = a.y - box.t;
  if (dx || dy) setT({ k, x: x + dx, y: y + dy }, true, 260);
}
function centerOn(item, animate = true) {
  const c = state.layout?.children.find((x) => x.id === item); if (!c) return;
  const a = freeArea();
  const baseK = (camTarget || state.t).k;
  const k = Math.max(baseK, 0.75);
  setT({ k, x: a.x + a.w / 2 - (c.x + c.width / 2) * k, y: a.y + a.h / 2 - (c.y + c.height / 2) * k }, animate, 320);
}

// ======================= selection =======================
function select(sel) {
  custom.panel = null; state.selected = sel; if (typeof sel === 'string' || sel === null) setHash(state.container, sel); applySelection(); renderPanel();
  // on a phone, tapping a box shows its details: open the sheet, then bring the box into the part of the screen the sheet leaves free
  if (sel && isPhone() && document.body.classList.contains('no-panel')) { setPanel(true); if (typeof sel === 'string') bringIntoView(sel); }
}
function applySelection() {
  const sel = state.selected;
  svg.classList.remove('dim');
  for (const g of state.chipEls?.values() || []) g.classList.remove('sel', 'hl');
  for (const { g, pg } of state.edgeEls?.values() || []) { g.classList.remove('hl'); pg.classList.remove('hl'); }
  if (!sel) return;
  const mark = (x) => { x.g.classList.add('hl'); x.pg.classList.add('hl'); };
  if (typeof sel === 'object' && sel.edge) {
    const x = state.edgeEls.get(sel.edge); if (!x) return;
    svg.classList.add('dim'); mark(x);
    for (const id of [x.e.a, x.e.b]) state.chipEls.get(id)?.classList.add('hl');
    return;
  }
  const g = state.chipEls?.get(sel); if (!g) return;
  svg.classList.add('dim'); g.classList.add('sel', 'hl');
  for (const x of state.edgeEls.values()) if (x.e.a === sel || x.e.b === sel) { mark(x); state.chipEls.get(x.e.a === sel ? x.e.b : x.e.a)?.classList.add('hl'); }
}

// ======================= chrome: context, crumbs, legend =======================
function renderContext() {
  if (state.container === 'q:answer') {
    $('#context').innerHTML = `<div class="k"><span class="ico" style="--c:var(--on)">${icon(state.answer.icon || 'spark')}</span>${h(state.answer.kind || 'Answer')} · ${plural(state.answer.items.length, 'card')}</div><h1>${h(state.answer.title)}</h1><p>${h(state.answer.question)}</p>`;
    return;
  }
  const i = info(state.container);
  const kind = state.container === 'root' ? 'Overview' : i.type === 'node' ? i.kind.charAt(0).toUpperCase() + i.kind.slice(1) : i.type === 'dir' ? 'Folder' : (i.type === 'file' || i.type === 'module') ? fileKindLabel(i.f) : i.type;
  const badge = state.container === 'root' ? '' : `<span class="ico" style="--c:${colorOf(i)}">${icon(iconKey(i))}</span>`;
  $('#context').innerHTML = `<div class="k">${badge}${h(kind)}</div><h1>${h(i.name)}</h1>${i.desc ? `<p class="cd" id="ctx-desc">${h(i.desc)}</p>` : ''}${state.view?.hidden ? `<p class="cx" style="color:var(--text-3);font-size:12.5px;margin-top:8px">${state.view.hidden} more exports aren't imported by name anywhere; they're listed in the details panel.</p>` : ''}${i.desc ? '<button type="button" class="ctx-more" aria-controls="ctx-desc" hidden></button>' : ''}`;
  foldContext();
}
/** On a phone the description folds to one line; the More / Less toggle shows only when there's more to read, and the choice is remembered on this device. */
function foldContext() {
  const ctx = $('#context'), more = ctx.querySelector('.ctx-more'), desc = ctx.querySelector('.cd');
  if (!more || !desc) return;
  const open = store.get('contextOpen', false);
  ctx.classList.add('folded');
  const long = desc.scrollHeight > desc.clientHeight + 1 || !!ctx.querySelector('.cx');
  ctx.classList.toggle('folded', !open);
  more.hidden = !long;
  desc.inert = isPhone() && long && !open; // folded on a phone: links on the hidden lines can't be tabbed to; More opens it
  more.textContent = open ? 'Less' : 'More';
  more.setAttribute('aria-expanded', String(open));
  more.onclick = () => { store.set('contextOpen', !open); foldContext(); };
}
function renderCrumbs() {
  const c = $('#crumbs'); c.innerHTML = '';
  const path = chain(state.container).slice().reverse();
  path.forEach((item, idx) => {
    if (idx) { const s = document.createElement('span'); s.className = 'sep'; s.textContent = '/'; c.appendChild(s); }
    const b = document.createElement('button');
    b.textContent = revealHidden(item === 'root' ? 'Overview' : item === 'q:answer' ? `${state.answer.kind || 'Answer'}: ${state.answer.title}` : info(item).name);
    if (item === state.container) b.className = 'cur';
    b.onclick = () => go(item, { select: path[idx + 1] || null, forceRoot: item === 'root', restore: true, zoomOut: true });
    c.appendChild(b);
  });
  $('#btn-up').hidden = state.container === 'root';
}
function renderLegend(view) {
  const effKind = (k) => (useTechTree && k === 'data') ? 'import' : k;
  const total = {}; for (const l of G.links) { const k = effKind(l.k); total[k] = (total[k] || 0) + 1; }
  const here = {}; for (const e of view.edges) here[e.k] = (here[e.k] || 0) + 1;
  const L = $('#legend'); L.innerHTML = '<div class="lh">Show connections</div>';
  const techRow = () => { const lab = document.createElement('label'); lab.className = 'tech' + (technical() ? '' : ' off'); lab.innerHTML = `<input type="checkbox" ${technical() ? 'checked' : ''}><span>Show technical detail</span><span class="tog" style="margin-left:auto"></span>`; lab.querySelector('input').onchange = (ev) => setTechnical(ev.target.checked); return lab; };
  let off = 0;
  for (const k of KINDS) {
    if (!total[k]) continue;
    if (!state.kinds[k]) off++;
    const lab = document.createElement('label');
    lab.className = state.kinds[k] ? '' : 'off';
    lab.innerHTML = `<input type="checkbox" ${state.kinds[k] ? 'checked' : ''}><span class="sw" style="background:var(--k-${k})"></span>${KIND_LABEL[k]}<span class="n">${here[k] || ''}</span><span class="tog"></span>`;
    lab.querySelector('input').onchange = (ev) => { state.kinds[k] = ev.target.checked; store.set('kinds', state.kinds); render({ keepTransform: true }); };
    L.appendChild(lab);
  }
  L.appendChild(techRow());
  if (recentBy.size) {
    const lab = document.createElement('label'); lab.className = 'tech' + (recentShown ? '' : ' off');
    lab.innerHTML = `<input type="checkbox" ${recentShown ? 'checked' : ''}><span>Highlight recent work</span><span class="tog" style="margin-left:auto"></span>`;
    lab.querySelector('input').onchange = (ev) => { setRecentShown(ev.target.checked); lab.classList.toggle('off', !ev.target.checked); };
    L.appendChild(lab);
  }
  const fb = $('#filters-btn');
  fb.querySelector('.badge')?.remove();
  if (off) fb.insertAdjacentHTML('beforeend', `<span class="badge">${off}</span>`);
  fb.classList.toggle('icon', !off);
}
