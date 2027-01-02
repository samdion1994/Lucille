// ======================= ask (Claude Code CLI or Codex via serve.mjs, or the Claude app) =======================
const Q = createGraphQuery(G);
const askState = { engine: null, sample: null, busy: false, ctl: null, session: null, turns: [], last: null };
const askInput = $('#ask-input'), askSend = $('#ask-send'), sheet = $('#ask-sheet'), warn = $('#ask-warn');
const DOCS = 'https://docs.claude.com/en/docs/claude-code/overview'; // the Claude app's tip: install the CLI
const WARNINGS = {
  no_engine: `Asking needs <b>${AGENT.cli}</b>. From the codebase root run <code>node floorplan/serve.mjs</code>${AGENT.id === 'claude' ? ', or open this map in the Claude app' : ''}.`,
  cli_missing: `Requires <b>${AGENT.cli}</b> installed to work. <a href="${AGENT.docs}" target="_blank" rel="noopener">Install it</a>, then restart <code>serve.mjs</code>.`,
  not_logged_in: `${Cap(AGENT.cli)} isn't signed in. ${AGENT.signIn}`,
  app_unavailable: `Claude isn't available for this map in this view.`,
  not_granted: `Claude access was declined for this map. Reload the page to be asked again.`,
  cli_tip: `Install the <b>Claude Code CLI</b> for a better experience: it can read your source code, not just this map. <a href="${DOCS}" target="_blank" rel="noopener">Install it</a>, then run <code>node floorplan/serve.mjs</code> in the codebase.`,
};
const AI_HINT_HIDE_KEY = 'zl-hide-map-ai-hint:v1';
let aiHintDismissedMem = false;
function isAiHintDismissed() {
  try { return localStorage.getItem(AI_HINT_HIDE_KEY) === '1'; } catch { return aiHintDismissedMem; }
}
function setAiHintDismissed(on) {
  aiHintDismissedMem = Boolean(on);
  try {
    if (on) localStorage.setItem(AI_HINT_HIDE_KEY, '1');
    else localStorage.removeItem(AI_HINT_HIDE_KEY);
  } catch {}
}
function setWarning(code) {
  warn.dataset.code = code || '';
  const compactOffline = code === 'cli_missing' || code === 'no_engine';
  document.body?.classList?.toggle?.('zl-ask-offline', compactOffline);
  if (!code) {
    warn.hidden = true;
    warn.classList.remove('info', 'compact', 'expanded', 'is-dismissed');
    return;
  }
  if (compactOffline) {
    const dismissed = isAiHintDismissed();
    warn.classList.add('compact');
    warn.classList.remove('info', 'expanded');
    warn.classList.toggle('is-dismissed', dismissed);
    warn.hidden = dismissed;
    warn.innerHTML = `<div class="aw-pill"><button type="button" class="aw-toggle" aria-expanded="false" aria-controls="ask-warn-detail"><i class="aw-dot" aria-hidden="true"></i><span>AI Ask offline · Setup</span><svg class="i aw-chev" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg></button><button type="button" class="aw-close" data-dismiss-hint title="Dismiss notice" aria-label="Dismiss AI Ask offline notice"><span aria-hidden="true">×</span></button></div><div class="aw-detail" id="ask-warn-detail" hidden><span>${WARNINGS[code] || h(code)}</span>${code === 'no_engine' ? '<button type="button" data-copycmd>Copy command</button>' : ''}</div>`;
    const toggle = warn.querySelector('.aw-toggle');
    const detail = warn.querySelector('.aw-detail');
    const closeBtn = warn.querySelector('[data-dismiss-hint]');
    toggle?.addEventListener('click', () => {
      const open = Boolean(detail?.hidden);
      if (detail) detail.hidden = !open;
      warn.classList.toggle('expanded', open);
      toggle.setAttribute('aria-expanded', String(open));
    });
    closeBtn?.addEventListener('click', () => {
      setAiHintDismissed(true);
      warn.classList.remove('expanded');
      warn.classList.add('is-dismissed');
      warn.hidden = true;
    });
  } else {
    warn.hidden = false;
    warn.classList.remove('compact', 'expanded', 'is-dismissed');
    warn.classList.toggle('info', code === 'cli_tip');
    warn.innerHTML = `<svg class="i" viewBox="0 0 24 24"><path d="M12 9v4M12 17h.01M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/></svg><span>${WARNINGS[code] || h(code)}</span>${code === 'no_engine' ? '<button type="button" data-copycmd>Copy command</button>' : code === 'cli_tip' ? '<button type="button" data-dismiss>Got it</button>' : ''}`;
    warn.querySelector('[data-dismiss]')?.addEventListener('click', () => setWarning(null));
  }
  warn.querySelector('[data-copycmd]')?.addEventListener('click', (e) => { const b = e.currentTarget; copy('node floorplan/serve.mjs', { select: warn.querySelector('code') }).then((ok) => { if (ok) b.textContent = 'Copied'; }); });
}
warn?.addEventListener('keydown', (ev) => {
  if (ev.key === 'Escape' && warn.classList.contains('compact') && warn.classList.contains('expanded')) {
    ev.preventDefault();
    ev.stopPropagation();
    const detail = warn.querySelector('.aw-detail');
    const toggle = warn.querySelector('.aw-toggle');
    if (detail) detail.hidden = true;
    warn.classList.remove('expanded');
    toggle?.setAttribute('aria-expanded', 'false');
    toggle?.focus?.();
  }
});
if (typeof MutationObserver === 'function' && warn) {
  new MutationObserver(() => {
    if (warn.classList.contains('is-dismissed') && !warn.hidden && (warn.dataset.code === 'cli_missing' || warn.dataset.code === 'no_engine')) {
      warn.hidden = true;
    }
  }).observe(warn, { attributes: true, attributeFilter: ['hidden'] });
}
function setEngine(engine, label, warning) {
  askState.engine = engine;
  $('#ask')?.classList.toggle('is-offline', !engine);
  if (engine) document.body?.classList?.remove?.('zl-ask-offline');
  const tag = $('#ask-engine');
  tag.className = 'engine ' + (engine ? 'ok' : 'warn');
  tag.innerHTML = `<i></i>${h(engine ? label : 'Unavailable')}${engine === 'app' ? `<button type="button" class="einfo" title="Install the Claude Code CLI for a better experience" aria-label="About the Claude Code CLI"><svg class="i" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/></svg></button>` : ''}`;
  tag.querySelector('.einfo')?.addEventListener('click', () => setWarning(warn.hidden || !warn.classList.contains('info') ? 'cli_tip' : null));
  tag.title = engine === 'cli' ? `Answers come from ${AGENT.cli} on this computer, which can read the source` : engine === 'app' ? 'Answers come from Claude in the Claude app, using the map (not the source files)' : '';
  askInput.disabled = !engine;
  askSend.disabled = !engine;
  askInput.placeholder = engine ? `Ask anything about ${G.project.name}…` : 'Asking is unavailable';
  if (typeof renderChips === 'function' && askState.context) renderChips();
  setWarning(warning || null);
  addModeSwitch();
}
async function detectEngine() {
  const S = window.FLOORPLAN_SERVER;
  if (S) { S.cli ? setEngine('cli', AGENT.app + (S.model ? ' · ' + S.model : '')) : setEngine(null, null, 'cli_missing'); return; }
  if (window.claude?.use) {
    setEngine(null, null); $('#ask-engine').innerHTML = '<i></i>connecting…';
    let sample = null;
    try { sample = await window.claude.use('sample'); } catch {}
    const lim = sample ? await sample.limits().catch(() => null) : null;
    if (sample && lim?.tools) { askState.sample = sample; setEngine('app', 'Claude'); return; }
    setEngine(null, null, 'app_unavailable');
    return;
  }
  setEngine(null, null, 'no_engine');
}

// tiny markdown: paragraphs, lists, **bold**, `code`, [[id]] references
function refChip(id) {
  const b = Q.brief(id);
  if (!b) return h(id);
  const ii = info(id);
  return `<span class="ref" data-ref="${hk(id)}" style="--c:${colorOf(ii)}"><i></i>${h(b.name)}</span>`;
}
function md(src) {
  const inline = (s) => h(s).replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/`([^`]+)`/g, '<code>$1</code>').replace(/\[\[([^\]]+)\]\]/g, (_, id) => refChip(id.replace(/&#39;|&quot;/g, '').trim()));
  const out = [];
  let list = null;
  for (const raw of String(src || '').split('\n')) {
    const line = raw.trim();
    const li = /^([-*]|\d+\.)\s+(.*)$/.exec(line);
    if (li) { const tag = /\d/.test(li[1]) ? 'ol' : 'ul'; if (list !== tag) { if (list) out.push(`</${list}>`); out.push(`<${tag}>`); list = tag; } out.push(`<li>${inline(li[2])}</li>`); continue; }
    if (list) { out.push(`</${list}>`); list = null; }
    if (line) out.push(`<p>${inline(line.replace(/^#+\s*/, ''))}</p>`);
  }
  if (list) out.push(`</${list}>`);
  return out.join('');
}

let askCloseTimer = 0;
function closeAskSheet() {
  clearTimeout(askCloseTimer);
  if (sheet.hidden) return;
  if (prefersReducedMotion()) { sheet.classList.remove('closing'); sheet.hidden = true; return; }
  sheet.classList.add('closing');
  askCloseTimer = setTimeout(() => { sheet.classList.remove('closing'); sheet.hidden = true; askCloseTimer = 0; }, 170);
}
function sheetShell(question, body) {
  clearTimeout(askCloseTimer); askCloseTimer = 0;
  sheet.classList.remove('closing');
  sheet.hidden = false;
  sheet.innerHTML = `<div class="sh"><span class="q" title="${h(question)}">${h(question)}</span>
    ${askState.last && state.container !== 'q:answer' ? '<button class="btn soft" data-act="board">Show answer board</button>' : ''}
    ${state.container === 'q:answer' ? '<button class="btn soft" data-act="map">Back to map</button>' : ''}
    <button class="btn icon" data-act="close" title="Close">${iconI('x')}</button></div><div class="sb">${body}</div>`;
  sheet.querySelector('[data-act="close"]').onclick = () => { if (askState.busy) cancelAsk(); closeAskSheet(); if (state.container === 'q:answer') backToMap(); else if (!state.userViewport) fit(true); };
  sheet.querySelector('[data-act="map"]')?.addEventListener('click', () => backToMap());
  sheet.querySelector('[data-act="board"]')?.addEventListener('click', () => go('q:answer'));
  sheet.querySelectorAll('[data-ref]').forEach((r) => r.onclick = () => {
    const id = r.dataset.ref;
    if (state.container === 'q:answer' && state.view.visible.includes(id)) { select(id); centerOn(id); } else reveal(id);
  });
  sheet.querySelectorAll('[data-follow]').forEach((b) => b.onclick = () => { askInput.value = b.dataset.follow; submitAsk(); });
  sheet.querySelector('[data-act="steps"]')?.addEventListener('click', () => {
    const a = askState.last;
    state.flow = { f: { title: a.title, steps: a.steps.map((s) => ({ ref: s.id, note: s.note })) }, i: 0, inPlace: true };
    flowStep();
  });
}
function showProgress(question, lines) {
  sheetShell(question, `<div class="progress">${lines.map((l, i) => `<div>${i === lines.length - 1 ? '<span class="spin"></span>' : '<span style="width:12px;display:inline-block;text-align:center">✓</span>'}${h(l)}</div>`).join('')}</div>`);
}
function renderAnswer(a) {
  const steps = a.steps?.length >= 2;
  sheetShell(a.question, `${md(a.answer)}
    <div class="sheet-actions">${steps ? `<button class="btn soft" data-act="steps">${iconI('right')}Walk through ${a.steps.length} steps</button>` : ''}</div>
    ${a.followups?.length ? `<div class="followups">${a.followups.slice(0, 3).map((f) => `<button data-follow="${hk(f)}">${h(f)}</button>`).join('')}</div>` : ''}`);
}
function showAnswer(raw, question) {
  const clean = (arr) => (Array.isArray(arr) ? arr : []).map((x) => typeof x === 'string' ? { id: x, note: '' } : x).filter((x) => x && Q.exists(String(x.id))).map((x) => ({ id: String(x.id), note: String(x.note || '') }));
  const items = clean(raw.items);
  const steps = clean(raw.steps);
  for (const s of steps) if (!items.some((x) => x.id === s.id)) items.push({ id: s.id, note: s.note });
  const a = { title: String(raw.title || 'Answer'), answer: String(raw.answer || ''), items: items.slice(0, 18), steps, followups: (raw.followups || []).map(String), question };
  askState.last = a;
  if (a.items.length) { state.answer = a; go('q:answer', { force: true, after: () => renderAnswer(a) }); }
  else renderAnswer(a);
}
function showFailure(question, code, message, partial) {
  if (code === 'not_logged_in' || code === 'not_granted') setWarning(code);
  if (code === 'not_granted' || code === 'sampling_disabled') setEngine(null, null, code === 'not_granted' ? 'not_granted' : 'app_unavailable');
  if (code === 'cancelled') { sheet.hidden = true; return; }
  const copy = { rate_limited: `${AGENT.name} is busy or you have hit a usage limit. Try again in a bit.`, not_logged_in: `${Cap(AGENT.cli)} needs you to sign in first.`, cli_missing: `${Cap(AGENT.cli)} not found.`, invalid_json: `${AGENT.name}'s answer couldn't be read as a map view. Try rephrasing.`, session_expired: `Your ${AGENT.name} session expired. Sign in again.` }[code];
  sheetShell(question, `<p class="err">${h(copy || message || 'Something went wrong.')}</p>${partial ? md(partial) : ''}${code === 'cli_error' && message ? `<p style="font-family:var(--mono);font-size:11px;color:var(--text-3)">${h(message.slice(0, 400))}</p>` : ''}`);
}
function setBusy(b) {
  askState.busy = b;
  askSend.classList.toggle('stop', b);
  askSend.innerHTML = b ? `<svg class="i" viewBox="0 0 24 24"><rect x="7" y="7" width="10" height="10" rx="2"/></svg>` : `<svg class="i" viewBox="0 0 24 24"><path d="M12 19V5M5 12l7-7 7 7"/></svg>`;
  askSend.title = b ? 'Stop' : 'Ask';
}
function cancelAsk() {
  askState.ctl?.abort();
  if (askState.engine === 'cli') fetch('/api/cancel', { method: 'POST', headers: { 'x-floorplan-token': window.FLOORPLAN_SERVER.token } }).catch(() => {});
}

// ---------- changing a blueprint from the map (served by serve.mjs) ----------
// The Ask bar gets an Ask / Change switch. A change goes to the agent, the server checks and saves the
// updated plan and redraws the map, every open tab reloads, and the new and changed cards are highlighted
// as recent work. What changed is kept across that reload in sessionStorage, with an Undo.
const CHANGE_KEY = 'floorplan-change';
// a server whose engine can't be held to the plan's format says change: false
const canChange = () => PLAN && askState.engine === 'cli' && window.FLOORPLAN_SERVER?.change !== false;
function setAskMode(m) {
  askState.mode = canChange() && m === 'change' ? 'change' : 'ask';
  $('#ask-mode')?.querySelectorAll('button').forEach((b) => { b.classList.toggle('on', b.dataset.m === askState.mode); b.setAttribute('aria-pressed', String(b.dataset.m === askState.mode)); });
  if (askState.engine) askInput.placeholder = askState.mode === 'change' ? 'Ask for a change, e.g. “also plan out refunds”…' : `Ask anything about ${G.project.name}…`;
  askSend.title = askState.busy ? 'Stop' : askState.mode === 'change' ? 'Make this change' : 'Ask';
}
function addModeSwitch() {
  if (!canChange() || $('#ask-mode')) return;
  const sw = document.createElement('span');
  sw.id = 'ask-mode';
  sw.innerHTML = '<button type="button" data-m="ask" title="Ask a question about the plan">Ask</button><button type="button" data-m="change" title="Ask for a change, addition or removal, and the map is redrawn">Change</button>';
  sw.querySelectorAll('button').forEach((b) => b.onclick = () => { setAskMode(b.dataset.m); askInput.focus(); });
  $('#ask-form').prepend(sw);
  setAskMode('ask');
}
const stash = { get: () => { try { return JSON.parse(sessionStorage.getItem(CHANGE_KEY) || 'null'); } catch { return null; } }, set: (v) => { try { v ? sessionStorage.setItem(CHANGE_KEY, JSON.stringify(v)) : sessionStorage.removeItem(CHANGE_KEY); } catch {} } };
async function requestChange(question) {
  setBusy(true);
  askState.ctl = new AbortController();
  const lines = ['Reading the plan…'];
  const progress = (t) => { lines.push(t); showProgress(question, lines.slice(-6)); };
  showProgress(question, lines);
  try {
    const r = await askViaCli(question, progress, 'change');
    stash.set({ question, title: r.title, summary: r.summary, followups: r.followups || [], undo: r.undo, at: Date.now() });
    progress('Redrawing the map');
    setTimeout(() => location.reload(), 4000); // in case the reload notice doesn't arrive
  } catch (e) {
    if (e?.name === 'AbortError') showFailure(question, 'cancelled');
    else if (e?.code === 'change_invalid' || e?.code === 'busy') sheetShell(question, `<p class="err">${h(String(e.message).split('\n')[0])}</p>${md(String(e.message).split('\n').slice(1).join('\n'))}`);
    else showFailure(question, e?.code || 'upstream_error', e?.message || String(e));
  } finally { setBusy(false); }
}
/** After the reload a change causes: what changed, with Undo and the changed cards on one board. */
function showChangeResult() {
  const c = stash.get();
  stash.set(null);
  if (!c) return;
  if (c.undone) { toast('Change undone'); return; }
  if (Date.now() - c.at > 120000) return;
  const items = (G.recent?.items || []).filter((x) => parentOf.has(x.id)).map((x) => ({ id: x.id, note: x.note }));
  closeSheet(); // a card in the link opens the details sheet on a phone, and it would sit on top of this summary
  sheetShell(c.question, `<p><strong>${h(c.title || 'Plan updated')}</strong></p>${md(c.summary)}
    <div class="sheet-actions">${items.length ? `<button class="btn soft" data-cr="show">${iconI('search')}Show ${plural(items.length, 'change')}</button>` : ''}<button class="btn soft" data-cr="undo">${iconI('left')}Undo</button></div>
    ${c.followups?.length ? `<div class="followups">${c.followups.slice(0, 3).map((f) => `<button data-cf="${hk(f)}">${h(f)}</button>`).join('')}</div>` : ''}`);
  sheet.querySelector('[data-cr="show"]')?.addEventListener('click', () => showBoard({ title: c.title || 'What changed', question: c.question, items }));
  sheet.querySelector('[data-cr="undo"]').addEventListener('click', async (ev) => {
    ev.currentTarget.disabled = true;
    const r = await fetch('/api/plan/undo', { method: 'POST', headers: { 'x-floorplan-token': window.FLOORPLAN_SERVER.token } }).then((x) => x.json()).catch(() => ({ ok: false, error: 'Could not reach the map server.' }));
    if (!r.ok) { toast(r.error || 'Couldn’t undo'); ev.currentTarget.disabled = false; return; }
    stash.set({ undone: true, at: Date.now() });
    setTimeout(() => location.reload(), 4000);
  });
  sheet.querySelectorAll('[data-cf]').forEach((b) => b.onclick = () => { setAskMode('change'); askInput.value = b.dataset.cf; submitAsk(); });
}

async function askViaCli(question, progress, mode = 'ask') {
  const res = await fetch('/api/ask', {
    method: 'POST', signal: askState.ctl.signal,
    headers: { 'content-type': 'application/json', 'x-floorplan-token': window.FLOORPLAN_SERVER.token },
    body: JSON.stringify({ question, mode, session: mode === 'ask' ? askState.session : undefined }),
  });
  if (!res.ok || !res.body) throw { code: 'cli_error', message: `Server returned ${res.status}` };
  const reader = res.body.getReader(), dec = new TextDecoder();
  let buf = '', answer = null;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf('\n\n')) >= 0) {
      const block = buf.slice(0, i); buf = buf.slice(i + 2);
      const ev = /^event: (.*)$/m.exec(block)?.[1], data = JSON.parse(/^data: (.*)$/m.exec(block)?.[1] || 'null');
      if (ev === 'progress') progress(data.text);
      else if (ev === 'answer') { answer = data; if (mode === 'ask') askState.session = data.session || askState.session; }
      else if (ev === 'failure') throw data;
    }
  }
  if (!answer) throw { code: 'cli_error', message: 'The CLI ended without an answer.' };
  return answer;
}

async function askViaApp(question, progress, mode = 'ask') {
  const clip = (v) => { const s = JSON.stringify(v); return s.length > 24000 ? s.slice(0, 24000) + '…(truncated)' : s; };
  const tools = [
    { name: 'find_items', description: 'Search the map by words. Returns up to 15 items {id, type, name, description, path}. kind optionally limits results to module, file, endpoint or symbol.',
      inputSchema: { type: 'object', properties: { query: { type: 'string' }, kind: { type: 'string', enum: ['module', 'file', 'endpoint', 'symbol'] } }, required: ['query'] },
      execute: ({ query, kind }) => { progress(`Searching the map for "${query}"`); return clip(Q.find(String(query), kind ? String(kind) : undefined)); } },
    { name: 'get_item', description: "Details of one map item by id: its description, parent module, children/files, endpoints, exports, and what it depends on and is used by (with ids).",
      inputSchema: { type: 'object', properties: { id: { type: 'string' } }, required: ['id'] },
      execute: ({ id }) => { const b = Q.brief(String(id)); progress(`Looking at ${b ? b.name : id}`); return clip(Q.show(String(id))); } },
    { name: 'dependency_path', description: 'Shortest chain of imports/HTTP calls from anything inside one item to anything inside another. Returns hops with ids.',
      inputSchema: { type: 'object', properties: { from: { type: 'string' }, to: { type: 'string' } }, required: ['from', 'to'] },
      execute: ({ from, to }) => { progress('Tracing a dependency path'); return clip(Q.path(String(from), String(to))); } },
  ];
  const flow = mode === 'flow';
  const rules = `${flow ? floorplanFlowInstructions(G, 'app') : floorplanAskInstructions(G, 'app')}\nThe JSON must match this schema:\n${JSON.stringify(flow ? FLOORPLAN_FLOW_SCHEMA : FLOORPLAN_ANSWER_SCHEMA)}\n\nMap overview:\n${clip(Q.overview())}`;
  const turns = [{ role: 'user', content: rules }, ...(flow ? [] : askState.turns.slice(-6)), { role: 'user', content: question }];
  const answer = await askState.sample.json(turns, { tools, signal: askState.ctl.signal });
  if (flow) return answer || {};
  askState.turns.push({ role: 'user', content: question }, { role: 'assistant', content: JSON.stringify({ title: answer?.title, answer: answer?.answer }) });
  return answer || {};
}

askState.context = [];
/** Pin a map item to the next question ("Ask about this"). */
function addAskContext(id) {
  if (!Q.exists(id)) return;
  askState.context = [...askState.context.filter((x) => x !== id), id].slice(-3);
  renderChips();
  askInput.focus();
}
function renderChips() {
  const box = $('#ask-chips');
  box.innerHTML = askState.context.map((id) => { const i = info(id); return `<span class="chip" title="${h(i.path || '')}"><span class="ico" style="--c:${colorOf(i)}">${icon(iconKey(i))}</span><span>${h(i.name)}</span><button type="button" data-rm="${hk(id)}" aria-label="Remove">${iconI('x')}</button></span>`; }).join('');
  box.querySelectorAll('[data-rm]').forEach((b) => b.onclick = () => { askState.context = askState.context.filter((x) => x !== b.dataset.rm); renderChips(); askInput.focus(); });
  askInput.placeholder = !askState.engine ? 'Asking is unavailable' : askState.mode === 'change' ? (askState.context.length ? 'What should change here?' : 'Ask for a change, e.g. “also plan out refunds”…') : askState.context.length ? 'Ask about this…' : `Ask anything about ${G.project.name}…`;
  askSend.disabled = !askState.engine;
}
askInput.addEventListener('keydown', (ev) => { if (ev.key === 'Backspace' && !askInput.value && askState.context.length) { askState.context.pop(); renderChips(); } });

async function submitAsk() {
  if (askState.busy) { cancelAsk(); return; }
  const ctxIds = askState.context.slice();
  let question = askInput.value.trim();
  if (!question && ctxIds.length) question = ctxIds.length === 1 ? `What is ${info(ctxIds[0]).name} and how does it fit in?` : `How do ${ctxIds.map((id) => info(id).name).join(' and ')} relate?`;
  if (!question || !askState.engine) return;
  askInput.value = '';
  askState.context = []; renderChips();
  if (askState.mode === 'change') return requestChange(ctxIds.length ? `${question}\n\nThis is about: ${ctxIds.map((id) => `${id} (${info(id).name})`).join(', ')}.` : question);
  const shown = question;
  // what Claude sees: the question plus the pinned items, by id, so it starts from them
  if (ctxIds.length) question += `\n\nFocus on these map items: ${ctxIds.map((id) => `${id} (${info(id).name})`).join(', ')}.`;
  setBusy(true);
  askState.ctl = new AbortController();
  const lines = ['Thinking…'];
  const progress = (t) => { lines.push(t); showProgress(shown, lines.slice(-6)); };
  showProgress(shown, lines);
  try {
    const raw = askState.engine === 'cli' ? await askViaCli(question, progress) : await askViaApp(question, progress);
    showAnswer(raw, shown);
  } catch (e) {
    if (e?.name === 'AbortError') showFailure(shown, 'cancelled');
    else showFailure(shown, e?.code || 'upstream_error', e?.message || String(e), e?.text && e.code !== 'invalid_json' ? e.text : '');
  } finally { setBusy(false); }
}
$('#ask-form').addEventListener('submit', (ev) => { ev.preventDefault(); submitAsk(); });
askSend.addEventListener('click', (ev) => { if (askState.busy) { ev.preventDefault(); cancelAsk(); } });
if (!EXPORTED) detectEngine();
renderFlowMenu();
if (!EXPORTED) loadCustomFlows();
