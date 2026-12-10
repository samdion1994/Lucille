// lucille: the Ask bar. Starter questions built from this map for the mode in use (Analyst: a journey,
// the busiest dataset, the batch work; Developer: copybooks, updates, callers; Architect: shared
// data) show above the bar when it is empty and on the first screen's details;
// every answer is kept in this browser (like a saved flow) and listed under "Your answers", where
// one press shows it again with its cards. Only where `lu floorplan serve` answers the bar.
(() => {
  const SC = window.Floorplan;
  if (!SC || !window.FLOORPLAN_SERVER || SC.exported) return;
  const G = SC.graph;
  const { h, hk } = SC;
  const KEY = 'zl-answers:' + (G.project?.name || 'map');
  const MAX = 20;

  // ---------- starter questions (per mode: 10-modes.js) ----------
  const journey = (G.flows || []).find((f) => /^online\./.test(f.id));
  const users = new Map(); // datasets by how much the members use them
  for (const l of G.links || []) if (l.k === 'data' && l.b.startsWith('n:ext.datasets.')) users.set(l.b, (users.get(l.b) || 0) + l.w);
  const busiest = [...users].sort((a, b) => b[1] - a[1])[0];
  const area = (G.nodes || []).find((n) => n.id.startsWith('area.'));
  const most = (kind, target) => { // the member the most links of a kind point at
    const n = new Map();
    for (const l of G.links || []) {
      if (l.k !== kind || !l.b.startsWith('f:')) continue;
      if (target && (SC.info(l.b).f || {}).kind !== target) continue; // copybooks, not maps or PROCs
      n.set(l.b, (n.get(l.b) || 0) + 1);
    }
    const top = [...n].sort((a, b) => b[1] - a[1])[0];
    return top ? SC.info(top[0]).name : '';
  };
  function startersFor(mode) {
    const out = [];
    if (mode === 'developer') {
      const book = most('import', 'copybook');
      if (book) out.push(`What breaks if I change the copybook ${book}?`);
      if (busiest) out.push(`Which programs update ${SC.info(busiest[0]).name}, and on which lines?`);
      const called = most('call');
      if (called) out.push(`Who calls ${called}, and with what?`);
      return out;
    }
    if (mode === 'architect') {
      out.push('Where do the online screens and the batch share data?');
      if ((G.files || []).some((f) => /^Job/.test(f.d || ''))) out.push('Which datasets does the batch pass from job to job?');
      out.push('Which programs are the biggest, and what depends on them?');
      return out;
    }
    if (journey) out.push(`What happens when someone uses ${journey.title.replace(/^Online:\s*/, '').replace(/\s*\([A-Z0-9]{1,4}\)$/, '')}?`);
    if (busiest) out.push(`Which programs and jobs use ${SC.info(busiest[0]).name}, and which change it?`);
    if ((G.files || []).some((f) => /^Job/.test(f.d || ''))) out.push('What does the batch do each night, in order?');
    if (area) out.push(`What can people do in ${area.label.toLowerCase()}?`);
    return out;
  }
  const modeNow = () => (window.ZL_MODE ? window.ZL_MODE() : 'analyst');
  let starters = startersFor(modeNow());
  const ask = (q) => { hideChips(); SC.ask(q); };

  const style = document.createElement('style');
  style.textContent = `
#zl-starters { display: flex; flex-wrap: wrap; gap: 6px; margin: 0 0 8px; }
#zl-starters[hidden] { display: none; }
#zl-starters button { border: 0; border-radius: 14px; padding: 7px 12px; font-size: 12.5px; color: var(--text); background: var(--menu-solid); box-shadow: 0 0 0 1px rgba(var(--ink), .1); cursor: pointer; text-align: left; }
#zl-starters button:hover { background: var(--surface-hover, var(--raise)); }
`;
  document.head.appendChild(style);
  const form = document.getElementById('ask-form');
  const input = document.getElementById('ask-input');
  let chips = null;
  const fillChips = () => {
    chips.innerHTML = starters.map((q, i) => `<button type="button" data-s="${i}">${h(q)}</button>`).join('');
    chips.querySelectorAll('[data-s]').forEach((b) => b.addEventListener('mousedown', (ev) => { ev.preventDefault(); ask(starters[+b.dataset.s]); }));
  };
  if (form && input) {
    chips = document.createElement('div');
    chips.id = 'zl-starters';
    chips.hidden = true;
    fillChips();
    form.parentNode.insertBefore(chips, form);
    window.addEventListener('zl-mode', (ev) => { starters = startersFor(ev.detail); fillChips(); });
    const sync = () => { chips.hidden = !starters.length || !(document.activeElement === input && !input.value.trim()); };
    input.addEventListener('focus', sync);
    input.addEventListener('input', sync);
    input.addEventListener('blur', () => setTimeout(sync, 0));
  }
  function hideChips() { if (chips) chips.hidden = true; }

  // ---------- kept answers ----------
  const load = () => { try { const v = SC.store.get(KEY, []); return Array.isArray(v) ? v : []; } catch { return []; } };
  const save = (list) => { try { SC.store.set(KEY, list.slice(0, MAX)); } catch { /* the browser keeps nothing */ } };
  window.addEventListener('zl-answer', (ev) => {
    const a = ev.detail;
    if (!a || !a.answer) return;
    const kept = { question: a.question, title: a.title, answer: a.answer, items: a.items || [], steps: a.steps || [], at: new Date().toISOString() };
    save([kept, ...load().filter((x) => x.question !== kept.question)]);
    SC.refreshPanel();
  });
  function showKept(a) {
    const items = (a.items || []).filter((x) => SC.exists(x.id));
    SC.showPanel(`<div class="sec"><div class="ph"><span class="kind">Your answer</span></div><h2 class="pt">${h(a.title)}</h2><p class="pd">${h(a.question)}</p></div>
      <div class="sec">${SC.md(a.answer)}</div>
      ${items.length ? `<div class="sec"><div class="list"><a class="row" data-board><span class="dot" style="background:var(--accent)"></span><span class="rt"><div class="rn">Show its ${items.length} cards on the map</div></span></a></div></div>` : ''}`,
    (el) => el?.querySelector('[data-board]')?.addEventListener('click', (ev) => {
      ev.preventDefault();
      SC.showBoard({ kind: 'Answer', title: a.title, question: a.question, items, steps: (a.steps || []).filter((s) => SC.exists(s.id)) });
    }));
  }

  SC.addPanelSection('overview', () => {
    const kept = load();
    let html = '';
    if (starters.length) html += `<div class="sec"><h3>Ask about this app</h3><div class="list">${starters.map((q, i) => `<a class="row" data-s="${i}"><span class="dot" style="background:var(--accent)"></span><span class="rt"><div class="rn">${h(q)}</div></span></a>`).join('')}</div></div>`;
    if (kept.length) html += `<div class="sec"><h3>Your answers <span class="c">${kept.length}</span></h3><div class="list">${kept.map((a, i) => `<a class="row" data-k="${i}"><span class="dot" style="background:var(--accent)"></span><span class="rt"><div class="rn">${h(a.title)}</div><div class="rd">${h(a.question)}</div></span></a>`).join('')}</div></div>`;
    if (!html) return null;
    return {
      html,
      bind: (el) => {
        el?.querySelectorAll('[data-s]').forEach((r) => r.addEventListener('click', (ev) => { ev.preventDefault(); ask(starters[+r.dataset.s]); }));
        el?.querySelectorAll('[data-k]').forEach((r) => r.addEventListener('click', (ev) => { ev.preventDefault(); showKept(kept[+r.dataset.k]); }));
      },
    };
  });
})();
