// lucille: the CRUD matrix and the impact of a change.
//
// graph.crud (crud.py) says which program or job creates, reads, updates or
// deletes which dataset, DB2 table or IMS segment. This file:
//   - adds "Data it touches" (CRUD letters for programs, DISP for jobs) and "If this changes" (what a change
//     reaches, with "Show on map") to a member's or store's panel on the map;
//   - gives the Stitch shell two views, window.ZL_EXTRA_VIEWS.crud and .impact,
//     which 95-stitch-shell.js shows from its sidebar.
// The impact walk is impact.py's, step for step (lu floorplan query <map> impact).
(() => {
  const SC = window.Floorplan;
  if (!SC) return;
  const G = SC.graph;
  const h = SC.h;
  const crud = G.crud || { stores: [], members: [], cells: [] };
  const files = new Map((G.files || []).map((f) => [f.p, f]));
  const kindOf = (p) => (files.get(p) || {}).kind || '';
  const nameOf = (p) => (files.get(p) || {}).name || p;
  const LETTERS = { C: 'Create', R: 'Read', U: 'Update', D: 'Delete' };
  const MAX_ITEMS = 200;

  // ---------- the index (impact.py's _Index) ----------
  const moves = new Set();
  {
    const kinds = new Map();
    for (const [path, facts] of Object.entries(G.code || {})) {
      for (const c of facts.calls || []) {
        if (!c[2]) continue;
        const key = path + '\u0000' + c[2];
        if (!kinds.has(key)) kinds.set(key, new Set());
        kinds.get(key).add(String(c[3] || '').toUpperCase());
      }
    }
    for (const [key, found] of kinds) if (found.size === 1 && found.has('XCTL')) moves.add(key);
  }
  const callers = new Map();
  const callees = new Map();
  const includers = new Map();
  const push = (m, k, v) => { if (!m.has(k)) m.set(k, new Set()); m.get(k).add(v); };
  for (const l of G.links || []) {
    if (!l.a.startsWith('f:') || !l.b.startsWith('f:') || l.a === l.b) continue;
    const a = l.a.slice(2), b = l.b.slice(2);
    if (l.k === 'call' && !moves.has(a + '\u0000' + b)) { push(callers, b, a); push(callees, a, b); }
    // `EXEC PROC=P` is an import link: the job runs the PROC
    else if (l.k === 'import' && kindOf(b) === 'proc') { push(callers, b, a); push(callees, a, b); }
    else if (l.k === 'import') push(includers, b, a);
  }
  const changes = new Map(), writers = new Map(), readers = new Map();
  const rowsOf = new Map(), colsOf = new Map();
  for (const cell of crud.cells) {
    const [m, s, letters] = cell;
    const path = crud.members[m].ref.slice(2);
    if (/[CUD]/.test(letters)) { push(changes, path, s); push(writers, s, path); }
    if (letters.includes('R')) push(readers, s, path);
    if (!rowsOf.has(m)) rowsOf.set(m, []);
    rowsOf.get(m).push(cell);
    if (!colsOf.has(s)) colsOf.set(s, []);
    colsOf.get(s).push(cell);
  }
  const dispAt = new Map((crud.disp || []).map(([m, s, uses]) => [m + ',' + s, uses]));
  const memberIndex = new Map(crud.members.map((m, i) => [m.ref, i]));
  // a store by its card id, only where no other store shares that card
  // (several tables one DDL member defines): impact.py's store_index
  const storeIndex = new Map();
  const shared = new Set();
  crud.stores.forEach((s, i) => {
    if (!s.ref) return;
    if (storeIndex.has(s.ref)) shared.add(s.ref);
    else storeIndex.set(s.ref, i);
  });
  for (const ref of shared) storeIndex.delete(ref);
  const MEMBER_KINDS = ['program', 'copybook', 'bms', 'job', 'proc'];
  const COPIED_KINDS = ['copybook', 'bms'];
  // what a map id or picker target stands for: an f: member id, or a store's index
  function canon(target) {
    if (typeof target === 'number') return crud.stores[target] ? target : null;
    const path = target.startsWith('f:') && files.has(target.slice(2)) ? target.slice(2) : null;
    if (path !== null && (MEMBER_KINDS.includes(kindOf(path)) || !storeIndex.has(target))) return target;
    return storeIndex.has(target) ? storeIndex.get(target) : null;
  }

  function closure(start, up) {
    const seen = new Set();
    const todo = [...start];
    while (todo.length) {
      for (const nxt of up.get(todo.pop()) || []) {
        if (!seen.has(nxt) && !start.has(nxt)) { seen.add(nxt); todo.push(nxt); }
      }
    }
    return seen;
  }
  function runBy(programs, members) {
    const direct = new Set();
    for (const p of programs) for (const a of callers.get(p) || []) if (['job', 'proc'].includes(kindOf(a))) direct.add(a);
    const procs = new Set([...direct, ...members].filter((p) => kindOf(p) === 'proc'));
    for (const j of closure(procs, callers)) if (['job', 'proc'].includes(kindOf(j))) direct.add(j);
    return direct;
  }
  const item = (ref, note = '') => {
    if (ref.startsWith('r:')) {
      const r = (G.routes || [])[+ref.slice(2)] || {};
      return { ref, name: `${r.m || 'TRAN'} ${r.p || ''}`.trim(), note };
    }
    const p = ref.slice(2);
    return { ref, name: nameOf(p), note: note || kindOf(p) };
  };
  const storeItem = (s) => ({ ref: crud.stores[s].ref, name: crud.stores[s].name, note: crud.stores[s].kind });
  const GROUPS = [
    ['copied_by', 'Copy it'],
    ['readers_store', 'Read it'],
    ['writers_store', 'Change it'],
    ['callers', 'Call it, directly or through other programs'],
    ['jobs', 'Jobs that run it'],
    ['transactions', 'Transactions that start it'],
    ['changes', 'Data it creates, updates or deletes'],
    ['read_next', 'Read that data next'],
  ];

  // impact.py's impact_of, for an f: id or a store's card id / index
  // the last results asked for (panel selections and the Impact view), oldest dropped
  const cache = new Map();
  const CACHE_SIZE = 50;
  function impactOf(target) {
    const key = canon(target);
    if (key === null) return null;
    let result = cache.get(key);
    if (result) cache.delete(key);
    else result = walk(key);
    cache.set(key, result);
    if (cache.size > CACHE_SIZE) cache.delete(cache.keys().next().value);
    return result;
  }
  function walk(key) {
    const groups = {};
    let path = null, store = null, head;
    if (typeof key === 'number') store = key;
    else path = key.slice(2);
    let changed, changedMembers;
    if (path !== null) {
      const k = kindOf(path);
      if (COPIED_KINDS.includes(k)) {
        const copied = closure(new Set([path]), includers);
        groups.copied_by = [...copied].map((p) => item('f:' + p));
        changed = new Set([...copied].filter((p) => kindOf(p) === 'program'));
      } else changed = new Set(k === 'program' ? [path] : []);
      changedMembers = new Set(['job', 'proc'].includes(k) ? [path] : []);
      head = { ref: 'f:' + path, name: nameOf(path), kind: k };
    } else {
      const s = crud.stores[store];
      head = { ref: s.ref, name: s.name, kind: s.kind };
      const w = writers.get(store) || new Set(), r = readers.get(store) || new Set();
      groups.writers_store = [...w].map((p) => item('f:' + p));
      groups.readers_store = [...r].filter((p) => !w.has(p)).map((p) => item('f:' + p));
      changed = new Set([...w, ...r].filter((p) => kindOf(p) === 'program'));
      changedMembers = new Set([...w, ...r].filter((p) => ['job', 'proc'].includes(kindOf(p))));
    }
    const up = new Set([...closure(changed, callers)].filter((p) => kindOf(p) === 'program'));
    const programs = new Set([...changed, ...up]);
    groups.callers = [...up].map((p) => item('f:' + p));
    groups.jobs = [...runBy(programs, changedMembers)].filter((p) => !changedMembers.has(p)).map((p) => item('f:' + p));
    groups.transactions = (G.routes || []).map((r, i) => (programs.has(r.f) ? item('r:' + i) : null)).filter(Boolean);
    if (path !== null && !COPIED_KINDS.includes(kindOf(path))) {
      // a job or PROC changes what the programs its steps run change
      const isRunner = ['job', 'proc'].includes(kindOf(path));
      const runs = new Set(isRunner ? [...closure(new Set([path]), callees)].filter((p) => kindOf(p) === 'program') : []);
      const touched = new Set();
      for (const p of [...changed, ...changedMembers, ...runs]) for (const s of changes.get(p) || []) touched.add(s);
      groups.changes = [...touched].sort((a, b) => a - b).map(storeItem);
      const moved = new Set([...programs, ...changedMembers, ...runs, ...closure(new Set([path]), callees)]);
      const nxt = new Set();
      for (const s of touched) for (const r of readers.get(s) || []) if (!moved.has(r)) nxt.add(r);
      groups.read_next = [...nxt].map((p) => item('f:' + p));
    }
    const out = [];
    for (const [key, label] of GROUPS) {
      const list = (groups[key] || []).slice().sort((a, b) => a.name.localeCompare(b.name) || a.ref.localeCompare(b.ref));
      if (list.length) out.push({ key, label, total: list.length, items: list.slice(0, MAX_ITEMS) });
    }
    return { target: head, groups: out, total: out.reduce((n, g) => n + g.total, 0) };
  }

  function showOnMap(result) {
    const items = [];
    const steps = [];
    for (const g of result.groups) {
      for (const it of g.items) {
        if (it.ref && SC.exists(it.ref) && !items.some((x) => x.id === it.ref)) items.push({ id: it.ref, note: g.label });
      }
    }
    if (result.target.ref && SC.exists(result.target.ref)) {
      items.unshift({ id: result.target.ref, note: 'What changes' });
      steps.push({ id: result.target.ref, note: 'What changes' });
    }
    SC.showBoard({
      kind: 'Impact',
      icon: 'flow',
      title: `If ${result.target.name} changes`,
      question: `${result.total} ${result.total === 1 ? 'item' : 'items'} it may reach${items.length > 24 ? ', the first 24 shown' : ''}`,
      items,
      steps,
    });
  }

  // a click, Enter or Space on a control that is not a native button
  function activate(el, fn) {
    el.addEventListener('click', fn);
    el.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); fn(); }
    });
  }

  // ---------- panel sections on the map ----------
  const letterChips = (letters) => [...letters].map((x) => `<span class="zl-crud-l zl-crud-${x}" title="${LETTERS[x]}">${x}</span>`).join('');
  const useLoc = ([step, dd, , , line]) => {
    const where = step && dd ? `${step}.${dd}` : (step || dd || '');
    return where + (line ? `${where ? ' ' : ''}(line ${line})` : '');
  };
  const dispSummary = (uses) => uses.map((u) => {
    const loc = useLoc(u);
    const text = u[2] || `${u[3]} (default)`;
    return loc ? `${loc}: ${text}` : text;
  }).join('; ');
  function dispChips(uses, max = Infinity) {
    const groups = [];
    const byKey = new Map();
    for (const u of uses) {
      const [, , coded, effective] = u;
      const text = coded || effective;
      if (!text) continue;
      const isDefault = !coded;
      const key = (isDefault ? 'd:' : 'c:') + text;
      let g = byKey.get(key);
      if (!g) {
        g = { text, isDefault, effective, locs: [] };
        byKey.set(key, g);
        groups.push(g);
      }
      const loc = useLoc(u);
      if (loc) g.locs.push(loc);
    }
    const shown = groups.slice(0, max).map((g) => {
      const parts = [];
      if (g.locs.length) parts.push(g.locs.join(', '));
      if (g.isDefault) parts.push('no DISP coded: the JCL default');
      else if (g.effective && g.effective !== g.text) parts.push(`effective ${g.effective}`);
      const cls = g.isDefault ? 'zl-disp zl-disp-default' : 'zl-disp';
      return `<span class="${cls}" title="${SC.hk(parts.join(' — '))}">${h(g.text)}</span>`;
    });
    if (groups.length > max) {
      shown.push(`<span class="zl-disp-more" title="${SC.hk(groups.slice(max).map((g) => g.text).join(', '))}">+${groups.length - max}</span>`);
    }
    return shown.join('');
  }
  function chipsFor(m, s, letters, max = Infinity) {
    if (['job', 'proc'].includes(crud.members[m]?.kind)) {
      const uses = dispAt.get(m + ',' + s) || [];
      if (uses.length) return dispChips(uses, max);
    }
    return letterChips(letters);
  }
  function crudRows(id) {
    if (memberIndex.has(id)) {
      const m = memberIndex.get(id);
      return (rowsOf.get(m) || []).map(([, s, letters]) => ({ m, s, ref: crud.stores[s].ref, name: crud.stores[s].name, letters }));
    }
    const store = canon(id);
    if (typeof store === 'number') {
      return (colsOf.get(store) || []).map(([m, , letters]) => ({ m, s: store, ref: crud.members[m].ref, name: crud.members[m].name, letters }));
    }
    return [];
  }
  SC.addPanelSection('item', (id) => {
    if (typeof id !== 'string') return null;
    const rows = crudRows(id);
    const reach = impactOf(id);
    if (!rows.length && (!reach || !reach.total)) return null;
    const list = rows.slice(0, 30).map((r) => `<a class="row" ${r.ref && SC.exists(r.ref) ? `data-go="${SC.hk(r.ref)}" tabindex="0" role="link"` : ''}><span class="rt"><div class="rn">${h(r.name)}</div></span><span class="zl-crud-chips">${chipsFor(r.m, r.s, r.letters)}</span></a>`).join('');
    const counts = reach ? reach.groups.map((g) => `<div><b>${g.total}</b><span>${h(g.label.split(',')[0].toLowerCase())}</span></div>`).slice(0, 4).join('') : '';
    return {
      html: `${rows.length ? `<div class="sec"><h3>Data it touches</h3><div class="list">${list}</div>${rows.length > 30 ? `<p class="pd">and ${rows.length - 30} more in the CRUD matrix</p>` : ''}</div>` : ''}
        ${reach && reach.total ? `<div class="sec"><h3>If this changes</h3><div class="stats">${counts}</div>
          <div class="actions" style="margin-top:10px"><button class="btn soft" data-zl-impact-map>Show on map</button><button class="btn soft" data-zl-impact-page>All of it</button></div></div>` : ''}`,
      bind: (el) => {
        if (!el) return;
        el.querySelectorAll('[data-go]').forEach((a) => activate(a, () => SC.reveal(a.dataset.go)));
        el.querySelector('[data-zl-impact-map]')?.addEventListener('click', () => showOnMap(reach));
        el.querySelector('[data-zl-impact-page]')?.addEventListener('click', () => {
          impactState.target = canon(id);
          window.ZL_SHOW_VIEW?.('impact');
        });
      },
    };
  });

  // ---------- styles ----------
  const style = document.createElement('style');
  style.textContent = `
.zl-crud-l { display:inline-block; min-width:16px; text-align:center; font: 600 11px/16px var(--mono, monospace); border-radius:4px; margin-left:2px; color: var(--frappe-crust, #232634); }
.zl-crud-C { background: var(--frappe-green, #a6d189); }
.zl-crud-R { background: var(--frappe-blue, #8caaee); }
.zl-crud-U { background: var(--frappe-yellow, #e5c890); }
.zl-crud-D { background: var(--frappe-red, #e78284); }
.zl-disp { display:inline-block; padding:0 4px; font: 600 11px/16px var(--mono, monospace); border-radius:4px; margin-left:2px; border:1px solid var(--frappe-overlay0, #737994); color: var(--frappe-text, #c6d0f5); background: var(--frappe-surface0, #414559); white-space:nowrap; }
.zl-disp-default { border-style:dashed; color: var(--frappe-subtext0, #a5adce); }
.zl-disp-more { display:inline-block; padding:0 4px; font: 600 11px/16px var(--mono, monospace); color: var(--frappe-subtext0, #a5adce); margin-left:2px; white-space:nowrap; }
.zl-crud-btn { all: unset; cursor: pointer; }
.zl-crud-btn:focus-visible { outline: 2px solid var(--frappe-blue, #8caaee); outline-offset: 2px; border-radius: 3px; }
.zl-crud-chips { margin-left:auto; white-space:nowrap; }
.zl-crud-wrap { overflow:auto; max-height: calc(100vh - 260px); border:1px solid var(--hair, #414559); border-radius:10px; }
.zl-crud-table { border-collapse:separate; border-spacing:0; font-size:12px; }
.zl-crud-table th, .zl-crud-table td { border-bottom:1px solid var(--hair, #414559); border-right:1px solid var(--hair, #414559); padding:4px 6px; }
.zl-crud-table thead th { position:sticky; top:0; background: var(--frappe-mantle, #292c3c); z-index:2; vertical-align:bottom; }
.zl-crud-table thead th.zl-crud-col { writing-mode: vertical-rl; transform: rotate(180deg); white-space:nowrap; max-height:180px; font-weight:500; cursor:pointer; color: var(--frappe-subtext1, #b5bfe2); }
.zl-crud-table thead th.zl-crud-col:hover { color: var(--frappe-text, #c6d0f5); }
.zl-crud-table tbody th { position:sticky; left:0; background: var(--frappe-mantle, #292c3c); text-align:left; white-space:nowrap; font: 500 12px var(--mono, monospace); cursor:pointer; z-index:1; }
.zl-crud-table tbody th:hover { color: var(--frappe-blue, #8caaee); }
.zl-crud-table thead th.zl-crud-corner { left:0; z-index:3; text-align:left; }
.zl-crud-table td { text-align:center; white-space:nowrap; min-width:22px; }
.zl-crud-legend { display:flex; gap:14px; align-items:center; font-size:12px; color: var(--frappe-subtext0, #a5adce); margin: 8px 0 12px; flex-wrap:wrap; }
.zl-impact-groups { display:grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap:16px; margin-top:16px; }
.zl-impact-group { background: rgba(41, 44, 60, 0.72); border:1px solid var(--hair, #414559); border-radius:10px; padding:16px; }
.zl-impact-group h2 { font-size:14px; margin:0 0 4px; }
.zl-impact-group p { font-size:12px; margin:0 0 10px; color: var(--frappe-subtext0, #a5adce); }
.zl-impact-item { display:flex; justify-content:space-between; gap:8px; padding:4px 6px; border-radius:6px; font: 12px var(--mono, monospace); cursor:pointer; }
.zl-impact-item:hover { background: var(--frappe-surface0, #414559); }
.zl-impact-item span:last-child { color: var(--frappe-subtext0, #a5adce); font-family: inherit; }
.zl-impact-pick { display:flex; gap:10px; align-items:center; flex-wrap:wrap; }
.zl-impact-pick input { min-width: min(320px, 100%); }
.zl-impact-pick [hidden] { display:none !important; }
`;
  document.head.appendChild(style);

  // ---------- shell views ----------
  const crudState = { query: '', kind: 'all', rows: 'all' };
  const impactState = { target: '' };
  const MAX_COLS = 80;
  // column headers: a dataset keeps its last three name parts, more where two
  // shown columns would otherwise read the same
  function headers(stores) {
    const parts = stores.map((s) => (crud.stores[s].kind === 'dataset' ? crud.stores[s].name.split('.') : null));
    const keep = stores.map(() => 3);
    const label = (i) => (parts[i] ? parts[i].slice(-keep[i]).join('.') : crud.stores[stores[i]].name);
    for (let round = 0; round < 64; round += 1) {
      const seen = new Map();
      stores.forEach((_, i) => { const k = label(i); seen.set(k, [...(seen.get(k) || []), i]); });
      let grew = false;
      for (const same of seen.values()) {
        if (same.length < 2) continue;
        for (const i of same) if (parts[i] && keep[i] < parts[i].length) { keep[i] += 1; grew = true; }
      }
      if (!grew) break;
    }
    return new Map(stores.map((s, i) => [s, label(i)]));
  }

  function filtered() {
    const q = crudState.query.trim().toUpperCase();
    const storeOk = (s) => crudState.kind === 'all' || crud.stores[s].kind === crudState.kind;
    // the Jobs filter keeps PROCs too: both are JCL that runs the programs
    const memberOk = (m) => crudState.rows === 'all' || crud.members[m].kind === crudState.rows
      || (crudState.rows === 'job' && crud.members[m].kind === 'proc');
    const cells = crud.cells.filter(([m, s]) => storeOk(s) && memberOk(m)
      && (!q || crud.members[m].name.toUpperCase().includes(q) || crud.stores[s].name.toUpperCase().includes(q)));
    const members = [...new Set(cells.map((c) => c[0]))].sort((a, b) => a - b);
    const used = new Map();
    for (const [, s] of cells) used.set(s, (used.get(s) || 0) + 1);
    const stores = [...used.keys()].sort((a, b) => (used.get(b) - used.get(a)) || crud.stores[a].name.localeCompare(crud.stores[b].name));
    return { cells, members, stores };
  }

  function csvCell(m, s, letters) {
    if (['job', 'proc'].includes(crud.members[m]?.kind)) {
      const uses = dispAt.get(m + ',' + s) || [];
      if (uses.length) {
        const seen = [];
        for (const u of uses) {
          const text = u[2] || u[3];
          if (text && !seen.includes(text)) seen.push(text);
        }
        return seen.join('; ');
      }
    }
    return letters;
  }

  function csv() {
    const { cells, members, stores } = filtered();
    const at = new Map(cells.map(([m, s, l]) => [m + ',' + s, csvCell(m, s, l)]));
    // quoted, and a label a spreadsheet would read as a formula kept as text
    const q = (x) => `"${String(x).replace(/^[=+\-@\t\r]/, "'$&").replace(/"/g, '""')}"`;
    const lines = [['member', 'kind', ...stores.map((s) => crud.stores[s].name)].map(q).join(',')];
    for (const m of members) lines.push([crud.members[m].name, crud.members[m].kind, ...stores.map((s) => at.get(m + ',' + s) || '')].map(q).join(','));
    const blob = new Blob([lines.join('\r\n') + '\r\n'], { type: 'text/csv' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `${(G.project?.name || 'map').replace(/[^A-Za-z0-9_.-]+/g, '-')}-crud.csv`;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
  }

  function renderCrud(main, api) {
    const kinds = { all: crud.stores.length, dataset: 0, table: 0, ims_segment: 0 };
    for (const s of crud.stores) kinds[s.kind] = (kinds[s.kind] || 0) + 1;
    const pill = (group, key, label) => `<button type="button" class="zl-filter-pill ${crudState[group] === key ? 'active' : ''}" data-${group}="${key}">${label}</button>`;
    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>CRUD matrix</h1>
            <p>Which program creates, reads, updates or deletes which dataset, table or IMS segment, and the DISP each job's DDs give a dataset</p>
          </div>
          ${api.searchBoxHtml('zl-crud-search', 'Filter by program, job or store...', crudState.query)}
        </header>
        <div class="zl-filter-bar">
          ${pill('kind', 'all', `All stores (${kinds.all})`)}${pill('kind', 'dataset', `Datasets (${kinds.dataset})`)}${pill('kind', 'table', `DB2 tables (${kinds.table})`)}${pill('kind', 'ims_segment', `IMS segments (${kinds.ims_segment})`)}
          <span style="width:16px"></span>
          ${pill('rows', 'all', 'Programs and jobs')}${pill('rows', 'program', 'Programs')}${pill('rows', 'job', 'Jobs and PROCs')}
          <button type="button" class="zl-action-btn" id="zl-crud-csv" style="margin-left:auto">Download CSV</button>
        </div>
        <div class="zl-crud-legend">${Object.entries(LETTERS).map(([k, v]) => `<span>${letterChips(k)} ${v}</span>`).join('')}<span><span class="zl-disp">DISP</span> Jobs: the DISP their DDs code (hover for the steps)</span><span id="zl-crud-count"></span></div>
        <div class="zl-crud-wrap" id="zl-crud-wrap"></div>
        <div class="zl-empty" id="zl-crud-empty" hidden>Nothing matches the filter.</div>
      </div>`;
    const wrap = main.querySelector('#zl-crud-wrap');
    function draw() {
      const { cells, stores } = filtered();
      const shown = stores.slice(0, MAX_COLS);
      const visible = new Set(shown);
      const heads = headers(shown);
      // a member whose stores are all past the shown columns gets no empty row
      const members = [...new Set(cells.filter((c) => visible.has(c[1])).map((c) => c[0]))].sort((a, b) => a - b);
      const at = new Map(cells.map(([m, s, l, lines]) => [m + ',' + s, [l, lines]]));
      main.querySelector('#zl-crud-empty').hidden = members.length > 0;
      wrap.hidden = !members.length;
      main.querySelector('#zl-crud-count').textContent = `${members.length} ${members.length === 1 ? 'member' : 'members'} · ${stores.length} stores${stores.length > MAX_COLS ? ` (the ${MAX_COLS} most used shown; filter to see the rest)` : ''}`;
      wrap.innerHTML = `<table class="zl-crud-table"><thead><tr><th class="zl-crud-corner">Member</th>${shown.map((s) => `<th class="zl-crud-col" scope="col"><button type="button" class="zl-crud-btn" data-store="${s}" title="${SC.hk(crud.stores[s].name)} (${SC.hk(crud.stores[s].kind)}): click for the impact of a change">${h(heads.get(s))}</button></th>`).join('')}</tr></thead>
        <tbody>${members.map((m) => `<tr><th scope="row"><button type="button" class="zl-crud-btn" data-member="${m}" title="${SC.hk(crud.members[m].ref.slice(2))}: click for the impact of a change">${h(crud.members[m].name)}${['job', 'proc'].includes(crud.members[m].kind) ? ` <span class="zl-cell-muted" style="font-size:10px">${crud.members[m].kind === 'proc' ? 'PROC' : 'job'}</span>` : ''}</button></th>${shown.map((s) => {
          const c = at.get(m + ',' + s);
          if (!c) return '<td></td>';
          const uses = crud.members[m].kind === 'job' ? (dispAt.get(m + ',' + s) || []) : [];
          const detail = uses.length
            ? dispSummary(uses)
            : `${[...c[0]].map((x) => LETTERS[x]).join(', ')}${c[1].length ? ` (lines ${c[1].join(', ')})` : ''}`;
          return `<td title="${SC.hk(`${crud.members[m].name} → ${crud.stores[s].name}: ${detail}`)}">${chipsFor(m, s, c[0], 2)}</td>`;
        }).join('')}</tr>`).join('')}</tbody></table>`;
      wrap.querySelectorAll('[data-member]').forEach((el) => el.addEventListener('click', () => { impactState.target = crud.members[+el.dataset.member].ref; api.setView('impact'); }));
      wrap.querySelectorAll('[data-store]').forEach((el) => el.addEventListener('click', () => { impactState.target = +el.dataset.store; api.setView('impact'); }));
    }
    api.bindSearchBox('zl-crud-search', (val) => { crudState.query = val; draw(); });
    main.querySelectorAll('[data-kind]').forEach((b) => b.addEventListener('click', () => { crudState.kind = b.dataset.kind; renderCrud(main, api); }));
    main.querySelectorAll('[data-rows]').forEach((b) => b.addEventListener('click', () => { crudState.rows = b.dataset.rows; renderCrud(main, api); }));
    main.querySelector('#zl-crud-csv').addEventListener('click', csv);
    draw();
  }

  // what the impact view can be asked about: members (by f: id), then stores
  // (by index); a label two share gets its path or a number added
  function choices() {
    const out = [];
    for (const f of G.files || []) if (MEMBER_KINDS.includes(f.kind)) out.push({ label: `${f.name} (${f.kind})`, name: f.name, more: f.p, target: 'f:' + f.p });
    crud.stores.forEach((s, i) => out.push({ label: `${s.name} (${s.kind.replace('_', ' ')})`, name: s.name, more: `#${i + 1}`, target: i }));
    const seen = new Map();
    for (const o of out) seen.set(o.label, (seen.get(o.label) || 0) + 1);
    for (const o of out) if (seen.get(o.label) > 1) o.label = `${o.label.slice(0, -1)}, ${o.more})`;
    return out;
  }

  // what was typed: an exact label, else the same label in any case, else a
  // bare name ("cvact01y" for "CVACT01Y (copybook)") that only one option has
  function pickOption(options, typed) {
    const want = typed.trim().toUpperCase();
    if (!want) return null;
    const exact = options.find((o) => o.label === typed.trim());
    if (exact) return exact;
    // in any case, or by the bare name, only when one option matches: two
    // labels that differ in case alone, or two programs named B (their
    // paths in the label), must be picked from the list
    const unique = (test) => {
      const hits = options.filter(test);
      return hits.length === 1 ? hits[0] : null;
    };
    return unique((o) => o.label.toUpperCase() === want)
      || unique((o) => String(o.name).toUpperCase() === want)
      || routeOption(options, want);
  }

  // a bare transaction id (CAUP, or TRAN CAUP): the program of the one
  // transaction with that id, as impact.py's route_program
  function routeOption(options, want) {
    const id = want.replace(/^TRAN\s+/, '').trim();
    const found = new Set((G.routes || []).filter((r) => String(r.p || '').toUpperCase() === id && files.has(r.f)).map((r) => r.f));
    if (found.size !== 1) return null;
    const target = 'f:' + [...found][0];
    return options.find((o) => o.target === target) || null;
  }

  function renderImpact(main, api) {
    const options = choices();
    const current = options.find((o) => o.target === impactState.target);
    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Impact of a change</h1>
            <p>Pick a program, copybook, job or store to see what a change to it may reach</p>
          </div>
        </header>
        <div class="zl-impact-pick">
          <div class="zl-search-wrap"><input id="zl-impact-input" class="zl-search-input" list="zl-impact-list" placeholder="CBTRN02C, CVACT01Y, ACCTDATA.VSAM.KSDS..." value="${SC.hk(current ? current.label : '')}" autocomplete="off" aria-label="What changes"></div>
          <datalist id="zl-impact-list">${options.map((o) => `<option value="${SC.hk(o.label)}"></option>`).join('')}</datalist>
          <button type="button" class="zl-action-btn" id="zl-impact-map" hidden>Show on map</button>
        </div>
        <div id="zl-impact-out"></div>
      </div>`;
    const out = main.querySelector('#zl-impact-out');
    const mapBtn = main.querySelector('#zl-impact-map');
    const input = main.querySelector('#zl-impact-input');
    function draw() {
      const pick = options.find((o) => o.target === impactState.target);
      const result = pick ? impactOf(pick.target) : null;
      mapBtn.hidden = !result || !result.total;
      if (!result) {
        out.innerHTML = `<p class="zl-cell-muted" style="margin-top:16px">Callers, the jobs and transactions that run them, the data it changes and who reads that next. Only what the scan resolved: dynamic calls it could not follow are not counted.</p>`;
        return;
      }
      if (!result.total) {
        out.innerHTML = `<p style="margin-top:16px">Nothing on the map depends on ${h(result.target.name)}.</p>`;
        return;
      }
      out.innerHTML = `<p style="margin-top:16px">A change to <b>${h(result.target.name)}</b> may reach ${result.total} ${result.total === 1 ? 'item' : 'items'}.</p>
        <div class="zl-impact-groups">${result.groups.map((g) => `<section class="zl-impact-group"><h2>${h(g.label)}</h2><p>${g.total}${g.total > g.items.length ? `, the first ${g.items.length} listed` : ''}</p>
          ${g.items.map((it) => `<div class="zl-impact-item" ${it.ref && SC.exists(it.ref) ? `data-ref="${SC.hk(it.ref)}" tabindex="0" role="link"` : ''} title="${SC.hk(it.ref || it.name)}"><span>${h(it.name)}</span><span>${h(it.note.replace('_', ' '))}</span></div>`).join('')}</section>`).join('')}</div>`;
      out.querySelectorAll('[data-ref]').forEach((el) => activate(el, () => api.openInMap(el.dataset.ref)));
      mapBtn.onclick = () => { api.setView('map'); showOnMap(result); };
    }
    input.addEventListener('change', () => {
      const pick = pickOption(options, input.value);
      // no match, or a name several items share: drop the last answer
      impactState.target = pick ? pick.target : null;
      draw();
      if (!pick && input.value.trim()) {
        out.innerHTML = `<p style="margin-top:16px">No single item is named ${h(input.value.trim())}: pick one from the list.</p>`;
      }
    });
    draw();
  }

  window.ZL_EXTRA_VIEWS = { crud: renderCrud, impact: renderImpact };
  // the shell drew its first view before this file ran: draw ours if asked for
  const first = location.hash.match(/^#view=(crud|impact)$/);
  if (first) window.ZL_SHOW_VIEW?.(first[1]);
  window.ZL_IMPACT = impactOf;
})();
