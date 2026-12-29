// ======================= flows =======================
const fm = $('#flowmenu');
fm.addEventListener('click', (ev) => ev.stopPropagation());
function renderFlowMenu() {
  fm.innerHTML = G.flows.map((f) => f.custom && !EXPORTED
    ? `<div class="r custom" data-flow="${hk(f.id)}"><div class="rt"><b>${h(f.title)}<span class="yours">yours</span></b><span>${f.steps.length} steps${f.description ? ' · ' + h(f.description) : ''}</span></div><button class="del" data-del="${hk(f.id)}" title="Delete flow">${iconI('x')}</button></div>`
    : `<div class="r" data-flow="${hk(f.id)}"><b>${h(f.title)}</b><span>${f.steps.length} steps${f.description ? ' · ' + h(f.description) : ''}</span></div>`).join('')
    + (EXPORTED ? (G.flows.length ? '' : '<div class="r" style="cursor:default"><span>No flows in this copy.</span></div>') : (G.flows.length ? '<div class="mi-sep"></div>' : '')
    + `<div class="r new" data-new>${iconI('spark')}<b>Request a new flow…</b></div>`);
  fm.querySelectorAll('[data-flow]').forEach((r) => r.onclick = () => { fm.classList.remove('open'); startFlow(r.dataset.flow); });
  fm.querySelectorAll('[data-del]').forEach((b) => b.onclick = (ev) => { ev.stopPropagation(); deleteCustomFlow(b.dataset.del); });
  const nf = fm.querySelector('[data-new]'); if (nf) nf.onclick = showFlowForm;
}
function showFlowForm() {
  fm.innerHTML = `<form class="ff"><label>Describe what to trace, and ${AGENT.name} builds a step-by-step flow through the map.</label>
    <textarea placeholder="e.g. How does an order end up charged through Stripe?" spellcheck="false"></textarea>
    ${askState.engine ? '' : `<div class="note">Needs ${AGENT.cli} (run node floorplan/serve.mjs)${AGENT.id === 'claude' ? ' or the Claude app' : ''}.</div>`}
    <div class="ffa"><button type="button" class="btn" data-cancel>Cancel</button><button type="submit" class="btn primary" ${askState.engine ? '' : 'disabled'}>Build flow</button></div></form>`;
  const form = fm.querySelector('form'), ta = form.querySelector('textarea');
  setTimeout(() => ta.focus(), 30);
  ta.addEventListener('keydown', (ev) => { if (ev.key === 'Enter' && !ev.shiftKey) { ev.preventDefault(); form.requestSubmit(); } if (ev.key === 'Escape') { ev.stopPropagation(); renderFlowMenu(); } });
  form.querySelector('[data-cancel]').onclick = renderFlowMenu;
  form.onsubmit = (ev) => { ev.preventDefault(); const p = ta.value.trim(); if (!p) return; fm.classList.remove('open'); renderFlowMenu(); requestFlow(p); };
}

// Custom flows persist next to the map when served (custom-flows.json, folded in by build.mjs),
// otherwise in this browser. Steps are saved with stable refs so they survive rebuilds.
const FLOWS_KEY = `flows:${G.project.name}`;
const stableRef = (id) => id.startsWith('r:') ? `route:${routes[+id.slice(2)].m} ${routes[+id.slice(2)].p}` : id.startsWith('s:') ? `sym:${symOf(id).f.p}#${symOf(id).s[0]}` : id;
function liveRef(ref) {
  if (ref.startsWith('route:')) { const i = routes.findIndex((r) => `${r.m} ${r.p}` === ref.slice(6)); return i < 0 ? null : 'r:' + i; }
  if (ref.startsWith('sym:')) { const p = ref.slice(4, ref.lastIndexOf('#')), nm = ref.slice(ref.lastIndexOf('#') + 1); const i = files.get(p)?.s?.findIndex((s) => s[0] === nm) ?? -1; return i < 0 ? null : `s:${p}#${i}`; }
  return Q.exists(ref) ? ref : null;
}
const toStored = (fl) => ({ id: fl.id, title: fl.title, description: fl.description, steps: fl.steps.map((s) => ({ ref: stableRef(s.ref), note: s.note })) });
function addFlow(stored) {
  if (G.flows.some((x) => x.id === stored.id)) return null;
  const steps = (stored.steps || []).map((s) => ({ ref: liveRef(s.ref), note: s.note || '' })).filter((s) => s.ref);
  if (steps.length < 2) return null;
  const fl = { id: stored.id, title: stored.title || 'Flow', description: stored.description || '', steps, custom: true };
  G.flows.push(fl);
  return fl;
}
const serverApi = (method, body) => fetch('/api/flows', { method, headers: { 'content-type': 'application/json', 'x-floorplan-token': window.FLOORPLAN_SERVER.token }, ...(body ? { body: JSON.stringify(body) } : {}) }).then((r) => r.json());
async function saveCustomFlow(fl) {
  if (window.FLOORPLAN_SERVER) { try { await serverApi('POST', { flow: toStored(fl) }); return; } catch {} }
  store.set(FLOWS_KEY, [...store.get(FLOWS_KEY, []).filter((x) => x.id !== fl.id), toStored(fl)]);
}
async function deleteCustomFlow(id) {
  G.flows = G.flows.filter((x) => x.id !== id);
  if (state.flow?.f.id === id) stopFlow();
  if (window.FLOORPLAN_SERVER) { try { await serverApi('DELETE', { id }); } catch {} }
  store.set(FLOWS_KEY, store.get(FLOWS_KEY, []).filter((x) => x.id !== id));
  renderFlowMenu();
}
async function loadCustomFlows() {
  for (const s of store.get(FLOWS_KEY, [])) addFlow(s);
  if (window.FLOORPLAN_SERVER) { try { for (const s of (await serverApi('GET')).flows || []) addFlow(s); } catch {} }
  renderFlowMenu();
}

// Served by serve.mjs: reload in place when the map is rebuilt (the view lives in the URL hash). If the
// server restarts, this tab's token is stale and the stream closes for good, so wait for it to come back.
(function liveReload() {
  const S = window.FLOORPLAN_SERVER;
  if (!S || typeof EventSource === 'undefined') return;
  const reload = () => { toast('Map updated'); setTimeout(() => location.reload(), 500); };
  const es = new EventSource('/api/events?token=' + encodeURIComponent(S.token));
  es.addEventListener('reload', reload);
  es.onerror = () => {
    if (es.readyState !== EventSource.CLOSED) return; // a dropped connection retries on its own
    // every second at first (a restart takes about that long), then every 5s, for up to 30 minutes
    const t0 = Date.now();
    const check = () => fetch('/', { cache: 'no-store' }).then((r) => (r.ok ? reload() : next()), next);
    const next = () => { const age = Date.now() - t0; if (age < 30 * 60000) setTimeout(check, age < 30000 ? 1000 : 5000); };
    check();
  };
})();

async function requestFlow(prompt) {
  if (!askState.engine) { setWarning(window.FLOORPLAN_SERVER ? 'cli_missing' : 'no_engine'); return; }
  if (askState.busy) cancelAsk();
  setBusy(true);
  askState.ctl = new AbortController();
  const label = `New flow: ${prompt}`;
  const lines = ['Thinking…'];
  const progress = (t) => { lines.push(t); showProgress(label, lines.slice(-6)); };
  showProgress(label, lines);
  try {
    const raw = askState.engine === 'cli' ? await askViaCli(prompt, progress, 'flow') : await askViaApp(prompt, progress, 'flow');
    const steps = (raw.steps || []).map((s) => ({ ref: String(s.id || ''), note: String(s.note || '') })).filter((s) => Q.exists(s.ref));
    if (steps.length < 2) throw { code: 'flow_empty', message: `${AGENT.name} couldn't find enough connected steps for that. Try naming where it starts or ends.` };
    const fl = { id: 'custom-' + Date.now().toString(36), title: String(raw.title || prompt).slice(0, 80), description: String(raw.description || ''), steps, custom: true };
    G.flows.push(fl);
    await saveCustomFlow(fl);
    renderFlowMenu();
    sheetShell(label, `<p>Added <strong>${h(fl.title)}</strong> to Flows, ${plural(fl.steps.length, 'step')}.${fl.description ? ' ' + h(fl.description) : ''}</p>
      <div class="sheet-actions"><button class="btn soft" data-play="${hk(fl.id)}">${iconI('right')}Play again</button></div>`);
    sheet.querySelector('[data-play]').onclick = () => startFlow(fl.id);
    startFlow(fl.id);
  } catch (e) {
    if (e?.name === 'AbortError') showFailure(label, 'cancelled');
    else showFailure(label, e?.code || 'upstream_error', e?.message || String(e));
  } finally { setBusy(false); }
}
const legendEl = $('#legend');
$('#flows-btn').onclick = (ev) => { ev.stopPropagation(); legendEl.classList.remove('open'); fm.classList.toggle('open'); };
$('#filters-btn').onclick = (ev) => { ev.stopPropagation(); fm.classList.remove('open'); legendEl.classList.toggle('open'); };
legendEl.addEventListener('click', (ev) => ev.stopPropagation());
window.addEventListener('click', () => { fm.classList.remove('open'); legendEl.classList.remove('open'); });
function startFlow(id) { const f = G.flows.find((x) => x.id === id); if (!f) return; state.flow = { f, i: 0 }; flowStep(); }
function stopFlow() { state.flow = null; document.body.classList.remove('in-flow'); $('#flowbar').hidden = true; vp.querySelectorAll('.flowfx').forEach((x) => x.remove()); select(null); }
function lcaContainer(a, b) {
  const cb = new Set(chain(b));
  for (const x of chain(a)) if (cb.has(x)) return (x === a || x === b) ? (parentOf.get(x) || 'root') : x;
  return 'root';
}
function flowStep() {
  document.body.classList.add('in-flow'); // answer walkthroughs and the tour play flows too
  const { f, i } = state.flow;
  const a = f.steps[i].ref, b = f.steps[i + 1]?.ref;
  const container = b ? lcaContainer(a, b) : parentOf.get(a) || 'root';
  const bar = $('#flowbar'); bar.hidden = false;
  bar.innerHTML = `<div class="ft"><div class="fk">${h(f.title)} · step ${i + 1} of ${f.steps.length}</div><b>${h(info(a).name)}</b>${b ? ` <span>→</span> <b>${h(info(b).name)}</b>` : ''}<br><span>${h(f.steps[i].note)}</span><div class="dots">${f.steps.map((_, k) => `<i class="${k <= i ? 'on' : ''}"></i>`).join('')}</div></div>
    <button class="btn icon" id="fl-prev" ${i === 0 ? 'disabled' : ''}>${iconI('left')}</button><button class="btn icon" id="fl-next">${iconI(i >= f.steps.length - 1 ? 'x' : 'right')}</button><button class="btn icon" id="fl-x" title="Exit">${iconI('x')}</button>`;
  $('#fl-prev').onclick = () => { state.flow.i--; flowStep(); };
  $('#fl-next').onclick = () => { if (state.flow.i >= f.steps.length - 1) stopFlow(); else { state.flow.i++; flowStep(); } };
  $('#fl-x').onclick = stopFlow;
  // an answer's walkthrough plays on the answer board itself
  if (state.flow.inPlace) { if (state.container === 'q:answer') highlightFlow(a, b); else go('q:answer', { after: () => highlightFlow(a, b) }); }
  else go(container, { after: () => highlightFlow(a, b) });
}
function highlightFlow(a, b) {
  vp.querySelectorAll('.flowfx').forEach((x) => x.remove());
  const ctx = { container: state.container, vis: new Set(state.view.visible), cchain: new Set(chain(state.container)) };
  const pa = project(a, ctx)?.item, pb = b ? project(b, ctx)?.item : null;
  svg.classList.add('dim');
  for (const g of state.chipEls.values()) g.classList.remove('hl', 'sel');
  for (const x of state.edgeEls.values()) { x.g.classList.remove('hl'); x.pg.classList.remove('hl'); }
  if (pa) state.chipEls.get(pa)?.classList.add('hl', 'sel');
  if (pb) state.chipEls.get(pb)?.classList.add('hl');
  if (!pa || !pb) return;
  let path = null;
  for (const x of state.edgeEls.values()) if ((x.e.a === pa && x.e.b === pb) || (x.e.a === pb && x.e.b === pa)) { x.g.classList.add('hl'); x.pg.classList.add('hl'); path = { d: x.d, reverse: x.e.a === pb }; break; }
  if (!path) {
    const A = state.layout.children.find((c) => c.id === pa), B = state.layout.children.find((c) => c.id === pb);
    const x1 = A.x + A.width, y1 = A.y + A.height / 2, x2 = B.x, y2 = B.y + B.height / 2, mx = (x1 + x2) / 2;
    path = { d: roundedPath([{ x: x1, y: y1 }, { x: mx, y: y1 }, { x: mx, y: y2 }, { x: x2, y: y2 }]), reverse: false };
    el('path', { class: 'flowlink flowfx', d: path.d }, state.fxLayer);
  }
  const dot = el('circle', { class: 'pulse flowfx', r: 4.5 }, state.fxLayer);
  const anim = el('animateMotion', { dur: '1.5s', repeatCount: 'indefinite', path: path.d, keyPoints: path.reverse ? '1;0' : '0;1', keyTimes: '0;1', calcMode: 'linear' }, dot);
  anim.beginElement?.();
}
