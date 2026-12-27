// lucille: the CRUD matrix and the impact of a change.
//
// graph.crud (crud.py) says which program or job creates, reads, updates or
// deletes which dataset, DB2 table or IMS segment, plus per-step grouped
// job/program/DISP/CRUD/risk details and dataset types. This file:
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
  const validLetters = (letters) => [...String(letters || '')].filter((x) => Object.prototype.hasOwnProperty.call(LETTERS, x));
  const MAX_ITEMS = 200;
  const MAX_PICKER_OPTIONS = 100;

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
  // the generations of one GDG are one data set for who writes and reads it
  // next (impact.py's siblings)
  const gdgGroups = new Map();
  crud.stores.forEach((st, i) => { if (st.gdg_base) gdgGroups.set(st.gdg_base, [...(gdgGroups.get(st.gdg_base) || []), i]); });
  const siblingsOf = (s) => (crud.stores[s].gdg_base ? gdgGroups.get(crud.stores[s].gdg_base) : [s]);
  for (const cell of crud.cells) {
    const [m, s, letters] = cell;
    const path = crud.members[m].ref.slice(2);
    if (/[CUD]/.test(letters)) push(changes, path, s);
    for (const t of siblingsOf(s)) {
      if (/[CUD]/.test(letters)) push(writers, t, path);
      if (letters.includes('R')) push(readers, t, path);
    }
    if (!rowsOf.has(m)) rowsOf.set(m, []);
    rowsOf.get(m).push(cell);
    if (!colsOf.has(s)) colsOf.set(s, []);
    colsOf.get(s).push(cell);
  }
  const dispAt = new Map((crud.disp || []).map(([m, s, uses]) => [m + ',' + s, uses]));
  const memberIndex = new Map(crud.members.map((m, i) => [m.ref, i]));
  // a store by its card id, only where no other store shares that card
  // (several tables one DDL member defines): impact.py's store_index
  // and the stores of a card several share (the segments of one DBD):
  // impact.py's stores_of_card; grouped in one pass over the stores
  const storeIndex = new Map();
  const cardStores = new Map();
  const byRef = new Map();
  crud.stores.forEach((s, i) => {
    if (!s.ref) return;
    if (!byRef.has(s.ref)) byRef.set(s.ref, []);
    byRef.get(s.ref).push(i);
  });
  for (const [ref, indices] of byRef) {
    if (indices.length > 1) cardStores.set(ref, indices);
    else storeIndex.set(ref, indices[0]);
  }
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
    const several = path !== null && !MEMBER_KINDS.includes(kindOf(path)) ? cardStores.get('f:' + path) : null;
    if (several) {
      head = { ref: 'f:' + path, name: nameOf(path), kind: kindOf(path) };
      const w = new Set(), r = new Set();
      for (const s of several) {
        for (const p of writers.get(s) || []) w.add(p);
        for (const p of readers.get(s) || []) r.add(p);
      }
      groups.writers_store = [...w].map((p) => item('f:' + p));
      groups.readers_store = [...r].filter((p) => !w.has(p)).map((p) => item('f:' + p));
      changed = new Set([...w, ...r].filter((p) => kindOf(p) === 'program'));
      changedMembers = new Set([...w, ...r].filter((p) => ['job', 'proc'].includes(kindOf(p))));
      path = null;
    } else if (path !== null) {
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

  function collectMapItems(result) {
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
    return { items, steps };
  }

  function showOnMap(result, onBeforeShow) {
    const { items, steps } = collectMapItems(result);
    if (!items.length) return false;
    if (onBeforeShow) onBeforeShow();
    SC.stopFlow?.();
    SC.showBoard({
      kind: 'Impact',
      icon: 'flow',
      title: `If ${result.target.name} changes`,
      question: `${result.total} ${result.total === 1 ? 'item' : 'items'} it may reach${result.total > 24 && items.length > 24 ? ', the first 24 shown' : ''}`,
      items,
      steps,
    });
    return true;
  }

  // ---------- panel sections on the map ----------
  const letterChips = (letters) => validLetters(letters)
    .map((x) => `<span class="zl-crud-l zl-crud-${SC.hk(x)}" title="${SC.hk(LETTERS[x])}">${h(x)}</span>`)
    .join('');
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
    const list = rows.slice(0, 30).map((r) => {
      const inner = `<span class="rt"><div class="rn">${h(r.name)}</div></span><span class="zl-crud-chips">${chipsFor(r.m, r.s, r.letters)}</span>`;
      return r.ref && SC.exists(r.ref)
        ? `<a class="row" data-go="${SC.hk(r.ref)}" tabindex="0" role="link">${inner}</a>`
        : `<div class="row" style="cursor:default">${inner}</div>`;
    }).join('');
    const counts = reach ? reach.groups.map((g) => `<div><b>${g.total}</b><span>${h(g.label.split(',')[0].toLowerCase())}</span></div>`).slice(0, 4).join('') : '';
    const canShowOnMap = Boolean(reach && reach.total && collectMapItems(reach).items.length > 0);
    return {
      html: `${rows.length ? `<div class="sec"><h3>Data it touches</h3><div class="list">${list}</div>${rows.length > 30 ? `<p class="pd">and ${rows.length - 30} more in the CRUD matrix</p>` : ''}</div>` : ''}
        ${reach && reach.total ? `<div class="sec"><h3>If this changes</h3><div class="stats">${counts}</div>
          <div class="actions" style="margin-top:10px">${canShowOnMap ? '<button type="button" class="btn soft" data-zl-impact-map>Show on map</button>' : ''}<button type="button" class="btn soft" data-zl-impact-page>All of it</button></div></div>` : ''}`,
      bind: (el) => {
        if (!el) return;
        // viewer.html already binds click -> reveal() on every [data-go]; only wire keyboard activation
        el.querySelectorAll('[data-go]').forEach((a) => {
          a.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' || e.key === ' ') {
              e.preventDefault();
              e.stopImmediatePropagation();
              SC.reveal(a.dataset.go);
            }
          });
        });
        el.querySelector('[data-zl-impact-map]')?.addEventListener('click', () => showOnMap(reach));
        el.querySelector('[data-zl-impact-page]')?.addEventListener('click', () => {
          impactState.target = canon(id);
          window.ZL_SHOW_VIEW?.('impact');
        });
      },
    };
  });

  const SEARCH_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>';

  // ---------- styles ----------
  const style = document.createElement('style');
  style.textContent = `
.zl-crud-l { display:inline-block; min-width:16px; text-align:center; font: 600 11px/16px var(--mono, monospace); border-radius:4px; color: var(--frappe-crust, #232634); }
.zl-crud-C { background: var(--frappe-green, #a6d189); }
.zl-crud-R { background: var(--frappe-blue, #8caaee); }
.zl-crud-U { background: var(--frappe-yellow, #e5c890); }
.zl-crud-D { background: var(--frappe-red, #e78284); }
.zl-crud-sep { color: var(--frappe-subtext1, #b5bfe2); margin: 0 2px; font: 500 11px var(--mono, monospace); }
.zl-crud-risk-red .zl-crud-sep, .zl-crud-risk-yellow .zl-crud-sep { color: var(--frappe-text, #c6d0f5); font-weight: 600; }
.zl-disp { display:inline-block; padding:0 4px; font: 600 11px/16px var(--mono, monospace); border-radius:4px; border:1px solid var(--frappe-overlay0, #737994); color: var(--frappe-text, #c6d0f5); background: var(--frappe-surface0, #414559); white-space:nowrap; }
.zl-disp-default { border-style:dashed; color: var(--frappe-subtext0, #a5adce); }
.zl-disp-cmd { border-style:dotted; color: var(--frappe-lavender, #babbf1); background: rgba(186, 187, 241, 0.12); border-color: rgba(186, 187, 241, 0.45); }
.zl-disp-more { display:inline-block; padding:0 4px; font: 600 11px/16px var(--mono, monospace); color: var(--frappe-subtext0, #a5adce); margin-left:2px; white-space:nowrap; }
.zl-crud-btn { all: unset; cursor: pointer; }
.zl-crud-btn:focus-visible { outline: 2px solid var(--frappe-blue, #8caaee); outline-offset: 2px; border-radius: 3px; }
.zl-crud-chips { margin-left:auto; white-space:nowrap; }
.zl-crud-chips .zl-crud-l, .zl-crud-chips .zl-disp { margin-left:2px; }
.zl-crud-page { max-width: 1400px; }
.zl-crud-page .zl-page-hdr { padding-bottom: 18px; }
.zl-crud-hdr-actions { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
.zl-crud-hdr-actions .zl-search-wrap { width: 300px; max-width: 100%; }
.zl-crud-hdr-actions .zl-back-btn { height: 36px; box-sizing: border-box; }
.zl-crud-toolbar { display:flex; flex-wrap:wrap; align-items:center; gap:8px 14px; padding: 12px 0 8px; }
.zl-crud-fgroup { display:inline-flex; align-items:center; gap:6px; flex-wrap:nowrap; max-width:100%; }
.zl-crud-flabel { font: 600 10.5px/1 var(--sans, sans-serif); text-transform:uppercase; letter-spacing:0.05em; color: var(--frappe-subtext0, #a5adce); white-space:nowrap; }
.zl-crud-seg { display:inline-flex; align-items:center; flex-wrap:nowrap; gap:2px; padding:2px; border-radius:7px; background: var(--frappe-crust, #232634); border:1px solid var(--hair, #414559); max-width:100%; overflow-x:auto; }
.zl-crud-seg-btn { padding:4px 9px; border-radius:5px; border:0; background:transparent; color: var(--frappe-subtext1, #b5bfe2); font-family:inherit; font-size:11.5px; font-weight:500; line-height:1.35; white-space:nowrap; cursor:pointer; transition: background-color 140ms ease, color 140ms ease; }
.zl-crud-seg-btn:hover { color: var(--frappe-text, #c6d0f5); background: rgba(198, 208, 245, 0.06); }
.zl-crud-seg-btn:focus-visible { outline: 2px solid var(--frappe-blue, #8caaee); outline-offset: 1px; }
.zl-crud-seg-btn.active { background: var(--frappe-surface0, #414559); color: var(--frappe-text, #c6d0f5); font-weight:600; box-shadow: inset 0 0 0 1px var(--hair-2, rgba(198, 208, 245, 0.2)); }
.zl-crud-seg-btn.active.is-filtered { background: rgba(186, 187, 241, 0.16); color: var(--frappe-lavender, #babbf1); box-shadow: inset 0 0 0 1px rgba(186, 187, 241, 0.42); }
.zl-crud-seg-btn.active.is-warn { background: rgba(229, 200, 144, 0.20); color: var(--frappe-text, #c6d0f5); box-shadow: inset 0 0 0 1px rgba(229, 200, 144, 0.55); }
.zl-crud-seg-btn.active.is-danger { background: rgba(231, 130, 132, 0.22); color: var(--frappe-text, #c6d0f5); box-shadow: inset 0 0 0 1px rgba(231, 130, 132, 0.55); }
.zl-crud-wrap { overflow:auto; max-height: clamp(320px, calc(100vh - 230px), 780px); border:1px solid var(--hair, #414559); border-radius:10px; }
.zl-crud-table { border-collapse:separate; border-spacing:0; font-size:12px; }
.zl-crud-table th, .zl-crud-table td { border-bottom:1px solid var(--hair, #414559); border-right:1px solid var(--hair, #414559); padding:5px 7px; box-sizing:border-box; }
.zl-crud-table thead { position:sticky; top:0; z-index:4; }
.zl-crud-table thead th { background: var(--frappe-mantle, #292c3c); vertical-align:bottom; text-align:left; font-weight:600; color: var(--frappe-subtext1, #b5bfe2); }
.zl-crud-table thead th.zl-crud-col { white-space:normal; word-break:break-word; overflow-wrap:anywhere; min-width:118px; max-width:200px; line-height:1.3; font: 600 11.5px/1.3 var(--mono, monospace); cursor:pointer; }
.zl-crud-table thead th.zl-crud-col:hover { color: var(--frappe-text, #c6d0f5); }
.zl-crud-table thead th.zl-crud-group-col { text-align:center; background: var(--frappe-crust, #232634); color: var(--frappe-text, #c6d0f5); font: 600 12px var(--mono, monospace); border-bottom:1px solid var(--frappe-surface1, #51576d); white-space:nowrap; }
.zl-crud-table thead th.zl-crud-step-col { min-width:110px; max-width:160px; font-weight:500; vertical-align:top; }
.zl-crud-table thead th.zl-crud-type-hdr { font: 500 10.5px/1.2 var(--sans, sans-serif); padding:3px 7px; background: var(--frappe-crust, #232634); color: var(--frappe-subtext0, #a5adce); vertical-align:middle; }
.zl-crud-table thead th.zl-crud-subhdr { font: 500 11px var(--sans, sans-serif); background: var(--frappe-crust, #232634); color: var(--frappe-subtext0, #a5adce); padding:3px 7px; }
.zl-crud-table thead th.zl-crud-corner { z-index:6; background: var(--frappe-mantle, #292c3c); color: var(--frappe-text, #c6d0f5); }
.zl-crud-table tbody th { background: var(--frappe-mantle, #292c3c); text-align:left; font: 500 12px var(--mono, monospace); z-index:1; }
.zl-crud-table tbody th:hover { color: var(--frappe-blue, #8caaee); }
.zl-crud-table tbody th.zl-crud-job-cell { vertical-align:top; background: var(--frappe-crust, #232634); font-weight:600; border-top:2px solid var(--frappe-surface1, #51576d); }
.zl-crud-table tbody tr.zl-crud-group-start td, .zl-crud-table tbody tr.zl-crud-group-start th { border-top:2px solid var(--frappe-surface1, #51576d); }
.zl-crud-table tbody th.zl-crud-step-cell { color: var(--frappe-subtext1, #b5bfe2); font-weight:500; }
.zl-crud-table tbody th.zl-crud-prog-cell { color: var(--frappe-text, #c6d0f5); font-weight:500; }
.zl-crud-table tbody th.zl-crud-ds-cell { white-space:normal; word-break:break-word; overflow-wrap:anywhere; font-weight:600; }
.zl-crud-table tbody td.zl-crud-type-cell { background: var(--frappe-mantle, #292c3c); text-align:left; white-space:nowrap; z-index:1; }
.zl-crud-pin-job, .zl-crud-pin-proc, .zl-crud-pin-step, .zl-crud-pin-prog, .zl-crud-pin-dd { position:sticky; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; padding-left:6px; padding-right:6px; }
.zl-crud-pin-ds, .zl-crud-pin-type { position:sticky; overflow:hidden; }
.zl-crud-table thead .zl-crud-pin-job, .zl-crud-table thead .zl-crud-pin-proc, .zl-crud-table thead .zl-crud-pin-step, .zl-crud-table thead .zl-crud-pin-prog, .zl-crud-table thead .zl-crud-pin-dd, .zl-crud-table thead .zl-crud-pin-ds, .zl-crud-table thead .zl-crud-pin-type { z-index:6; }
.zl-crud-table thead th:not([class*="zl-crud-pin-"]) { position:relative; }
.zl-col-grip { position:absolute; top:0; right:-3px; width:7px; height:100%; cursor:col-resize; z-index:7; }
.zl-col-grip:hover { background: rgba(140, 170, 238, 0.35); }
.zl-crud-table tbody th.zl-crud-dd-cell { color: var(--frappe-subtext0, #a5adce); font-weight:500; }
.zl-crud-table td.zl-crud-cell { text-align:center; white-space:nowrap; min-width:44px; }
.zl-crud-cell-inner { display:inline-flex; align-items:center; justify-content:center; gap:0; flex-wrap:nowrap; }
.zl-crud-risk-red { background: rgba(231, 130, 132, 0.24) !important; box-shadow: inset 0 0 0 1px rgba(231, 130, 132, 0.72); }
.zl-crud-risk-yellow { background: rgba(229, 200, 144, 0.22) !important; box-shadow: inset 0 0 0 1px rgba(229, 200, 144, 0.68); }
.zl-crud-risk-dot { display:inline-block; width:10px; height:10px; border-radius:3px; vertical-align:middle; margin-right:4px; }
.zl-crud-risk-dot-red { background: rgba(231, 130, 132, 0.45); border:1px solid #e78284; }
.zl-crud-risk-dot-yellow { background: rgba(229, 200, 144, 0.45); border:1px solid #e5c890; }
.zl-crud-type-pill { display:inline-block; padding:1px 6px; border-radius:4px; font: 600 10.5px/1.3 var(--sans, sans-serif); white-space:nowrap; border:1px solid transparent; }
.zl-type-vsam { background: rgba(186, 187, 241, 0.16); color: var(--frappe-lavender, #babbf1); border-color: rgba(186, 187, 241, 0.35); }
.zl-type-pdse { background: rgba(129, 200, 190, 0.16); color: var(--frappe-teal, #81c8be); border-color: rgba(129, 200, 190, 0.35); }
.zl-type-pds { background: rgba(140, 170, 238, 0.14); color: #a6c2ff; border-color: rgba(166, 194, 255, 0.35); }
.zl-type-seq { background: rgba(165, 173, 206, 0.14); color: var(--frappe-subtext1, #b5bfe2); border-color: rgba(165, 173, 206, 0.3); }
.zl-type-db2 { background: rgba(166, 209, 137, 0.16); color: var(--frappe-green, #a6d189); border-color: rgba(166, 209, 137, 0.35); }
.zl-type-ims { background: rgba(239, 159, 118, 0.16); color: var(--frappe-peach, #ef9f76); border-color: rgba(239, 159, 118, 0.35); }
.zl-crud-step-tag { display:block; font: 500 10.5px var(--mono, monospace); color: var(--frappe-subtext0, #a5adce); }
.zl-crud-proc-tag { color: var(--frappe-lavender, #babbf1); }
.zl-crud-prog-util { color: var(--frappe-subtext0, #a5adce); font-style:italic; }
.zl-crud-kind-tag { font: 500 10px var(--sans, sans-serif); color: var(--frappe-subtext0, #a5adce); margin-left:4px; }
.zl-crud-legend { display:flex; gap:10px 14px; align-items:center; font-size:12px; color: var(--frappe-subtext0, #a5adce); margin: 4px 0 8px; flex-wrap:wrap; }
.zl-crud-legend-key { display:inline-flex; align-items:center; gap:4px; white-space:nowrap; }
.zl-crud-rules-btn { display:inline-flex; align-items:center; gap:5px; padding:2px 8px; border-radius:999px; border:1px solid var(--hair-2, rgba(198, 208, 245, 0.18)); background: var(--frappe-mantle, #292c3c); color: var(--frappe-subtext1, #b5bfe2); font: 500 11.5px/1.4 var(--sans, sans-serif); cursor:pointer; white-space:nowrap; transition: border-color 140ms ease, color 140ms ease; }
.zl-crud-rules-btn:hover { border-color: var(--frappe-lavender, #babbf1); color: var(--frappe-text, #c6d0f5); }
.zl-crud-rules-btn:focus-visible { outline: 2px solid var(--frappe-blue, #8caaee); outline-offset: 2px; }
.zl-crud-rules-btn .zl-crud-risk-dot { margin-right: 0; }
.zl-crud-rules-panel { margin: 0 0 10px; padding: 10px 12px; border-radius: 8px; background: var(--frappe-mantle, #292c3c); border: 1px solid var(--hair, #414559); font-size: 12px; color: var(--frappe-subtext1, #b5bfe2); display: flex; flex-direction: column; gap: 6px; line-height: 1.45; }
.zl-crud-rules-panel[hidden] { display: none !important; }
.zl-crud-count { margin-left: auto; font-family: var(--mono, monospace); font-size: 11.5px; color: var(--frappe-subtext0, #a5adce); }
@media (max-width: 768px) {
  .zl-crud-hdr-actions { width: 100%; }
  .zl-crud-hdr-actions .zl-search-wrap { flex: 1 1 200px; width: auto; }
  .zl-crud-pin-job, .zl-crud-pin-proc, .zl-crud-pin-step, .zl-crud-pin-prog, .zl-crud-pin-dd,
  .zl-crud-pin-ds, .zl-crud-pin-type { position: static !important; left: auto !important; }
  .zl-crud-table thead .zl-crud-pin-job, .zl-crud-table thead .zl-crud-pin-proc,
  .zl-crud-table thead .zl-crud-pin-step, .zl-crud-table thead .zl-crud-pin-prog,
  .zl-crud-table thead .zl-crud-pin-dd, .zl-crud-table thead .zl-crud-pin-ds,
  .zl-crud-table thead .zl-crud-pin-type { z-index: 4; }
  .zl-crud-wrap { max-height: calc(100vh - 200px); }
}
@media (max-width: 600px) {
  .zl-crud-fgroup { flex-wrap: wrap; gap: 4px 6px; min-width: 0; max-width: 100%; }
  .zl-crud-seg { flex-wrap: wrap; overflow-x: visible; min-width: 0; max-width: 100%; box-sizing: border-box; }
  .zl-crud-seg-btn { padding: 4px 7px; font-size: 11px; }
}
.zl-impact-groups { display:grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap:16px; margin-top:16px; }
.zl-impact-group { background: rgba(41, 44, 60, 0.72); border:1px solid var(--hair, #414559); border-radius:10px; padding:16px; }
.zl-impact-group h2 { font-size:14px; margin:0 0 4px; color: var(--frappe-text, #c6d0f5); }
.zl-impact-group p { font-size:12px; margin:0 0 10px; color: var(--frappe-subtext0, #a5adce); }
.zl-impact-item { display:flex; align-items:center; justify-content:space-between; gap:8px; width:100%; padding:5px 8px; border:0; border-radius:6px; background:transparent; color: var(--frappe-text, #c6d0f5); font: 12px var(--mono, monospace); text-align:left; cursor:pointer; box-sizing:border-box; transition: background-color 140ms ease; }
.zl-impact-item:hover { background: var(--frappe-surface0, #414559); }
.zl-impact-item:focus-visible { outline: 2px solid var(--frappe-lavender, #babbf1); outline-offset: 1px; background: var(--frappe-surface0, #414559); }
.zl-impact-item-static { cursor:default; }
.zl-impact-item-static:hover { background:transparent; }
.zl-impact-item span:first-child { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; min-width:0; }
.zl-impact-item span:last-child { flex-shrink:0; color: var(--frappe-subtext0, #a5adce); font-family: var(--sans, sans-serif); font-size:11px; }
.zl-impact-count-pill { padding:1px 7px; border-radius:999px; background: var(--frappe-surface0, #414559); color: var(--frappe-subtext1, #b5bfe2) !important; font: 600 11px/1.4 var(--mono, monospace) !important; }
.zl-impact-pick { display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin-top:20px; }
.zl-impact-pick .zl-search-wrap { width: min(440px, 100%); flex: 0 1 440px; }
.zl-impact-pick input { min-width: min(320px, 100%); }
#zl-impact-input { padding-right: 40px; }
.zl-impact-pick .zl-back-btn { height: 36px; box-sizing: border-box; }
.zl-impact-pick [hidden] { display:none !important; }
.zl-impact-summary { overflow-wrap: anywhere; }
.zl-impact-target { overflow-wrap: anywhere; word-break: break-word; }
.zl-impact-section-hdr { display:flex; align-items:baseline; justify-content:space-between; gap:12px; flex-wrap:wrap; margin: 22px 0 4px; }
.zl-impact-section-hdr h2 { font-size:15px; font-weight:600; color: var(--frappe-text, #c6d0f5); margin:0; }
.zl-impact-section-hdr span { font-size:12px; color: var(--frappe-subtext0, #a5adce); }
`;
  document.head.appendChild(style);

  // ---------- shell views ----------
  const crudState = { query: '', kind: 'all', rows: 'all', axis: 'job', risk: 'all', procs: 'hide', widths: {}, rowPage: 1, colPage: 1 };

  // the pinned columns of each orientation, in order, with their default
  // widths; a dragged header's width replaces its default (crudState.widths)
  const PINS = {
    job: [['job', 108], ['proc', 74], ['step', 80], ['prog', 88], ['dd', 74]],
    dataset: [['ds', 220], ['type', 104]],
  };

  function widthCss() {
    const rules = [];
    for (const pins of Object.values(PINS)) {
      let left = 0;
      for (const [key, dflt] of pins) {
        const w = crudState.widths[key] || dflt;
        rules.push(`.zl-crud-pin-${key} { left:${left}px; width:${w}px; min-width:${w}px; max-width:${w}px; }`);
        left += w;
      }
    }
    for (const [key, w] of Object.entries(crudState.widths)) {
      if (key.startsWith('c:')) {
        const sel = `.zl-crud-table th[data-col="${key.slice(2)}"]`;
        rules.push(`${sel} { width:${w}px; min-width:${w}px; max-width:${w}px; }`);
      }
    }
    return rules.join('\n');
  }

  function applyWidths() {
    let el = document.getElementById ? document.getElementById('zl-crud-widths') : null;
    if (!el) {
      el = document.createElement('style');
      el.id = 'zl-crud-widths';
      document.head.appendChild(el);
    }
    el.textContent = widthCss();
  }

  const grip = (key) => `<span class="zl-col-grip" data-grip="${key}" title="Drag to resize"></span>`;

  // drag a header's right edge: its column (pinned or not) takes the width
  function startResize(ev, key, th) {
    ev.preventDefault();
    ev.stopPropagation();
    const startX = ev.clientX;
    const startW = th.getBoundingClientRect().width;
    const move = (e) => {
      crudState.widths[key] = Math.max(40, Math.round(startW + e.clientX - startX));
      applyWidths();
    };
    const up = () => {
      document.removeEventListener('mousemove', move);
      window.removeEventListener('mouseup', up);
      window.removeEventListener('blur', up);
    };
    document.addEventListener('mousemove', move);
    window.addEventListener('mouseup', up);
    window.addEventListener('blur', up);
  }
  const impactState = { target: '' };
  // one page of the matrix: at most this many columns and rows are drawn
  const MAX_COLS = 80;
  const ROWS_PER_PAGE = 100;

  function storeTypeLabel(store) {
    if (!store) return '';
    if (store.dataset_type) return store.dataset_type;
    if (store.kind === 'table') return 'DB2 Table';
    if (store.kind === 'ims_segment') return 'IMS Segment';
    return '';
  }

  function typeBadgeHtml(store) {
    const label = storeTypeLabel(store);
    if (!label) return '<span class="zl-cell-muted">—</span>';
    let cls = 'zl-type-seq';
    if (label === 'VSAM') cls = 'zl-type-vsam';
    else if (label.startsWith('PDSE')) cls = 'zl-type-pdse';
    else if (label.startsWith('PDS')) cls = 'zl-type-pds';
    else if (label === 'DB2 Table') cls = 'zl-type-db2';
    else if (label === 'IMS Segment') cls = 'zl-type-ims';
    return `<span class="zl-crud-type-pill ${cls}">${h(label)}</span>`;
  }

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

  // A step's cells as one row per DD (in line order), then a row for what
  // no DD names (tables, segments, control-card commands, literal datasets).
  // A map from before per-DD entries keeps one row per step.
  function ddRows(cells) {
    const rows = new Map();
    const other = new Map();
    const row = (dd) => { if (!rows.has(dd)) rows.set(dd, new Map()); return rows.get(dd); };
    const order = [];
    for (const c of cells) for (const d of c.dds || []) order.push([d.line || 0, d.dd]);
    order.sort((a, b) => a[0] - b[0] || a[1].localeCompare(b[1]));
    for (const [, dd] of order) row(dd);
    for (const c of cells) {
      if (!Array.isArray(c.dds)) { other.set(c.store, c); continue; }
      for (const d of c.dds) {
        row(d.dd).set(c.store, {
          store: c.store,
          disp: d.disp || '',
          disp_default: !!d.disp_default,
          disps: [{ dd: d.dd, coded: d.coded || '', effective: d.effective || '', line: d.line, inherited: d.inherited }],
          letters: d.letters || '',
          risk: d.risk || '',
          reasons: d.reasons || [],
        });
      }
      const cmds = (c.disps || []).filter((x) => !x.dd);
      if (!c.dds.length) other.set(c.store, c);
      else if (cmds.length) {
        other.set(c.store, { ...c, disp: '', disp_default: false, disps: cmds, letters: c.cmd_letters || '', risk: '', reasons: [] });
      }
    }
    const out = [...rows.entries()];
    if (other.size || !out.length) out.push(['', other]);
    return out;
  }

  // Build normalized step-grouped entries from crud.steps (or fallback from crud.cells / crud.disp
  // for older graphs lacking crud.steps).
  function allStepRows() {
    const jobSteps = new Map();
    if (Array.isArray(crud.steps) && crud.steps.length) {
      crud.steps.forEach((st, i) => {
        const m = st.member;
        if (!jobSteps.has(m)) jobSteps.set(m, []);
        const base = {
          member: m,
          stepKey: i,
          job: st.job || '',
          step: st.step || '',
          proc: st.proc || '',
          program: st.program || '',
          program_ref: st.program_ref || '',
        };
        for (const [dd, cellMap] of ddRows(st.cells || [])) jobSteps.get(m).push({ ...base, dd, cells: cellMap });
      });
      // a deck of several jobs names the job beside each step
      for (const rows of jobSteps.values()) {
        const jobs = new Set(rows.map((r) => r.job));
        if (jobs.size > 1) for (const r of rows) r.jobTag = r.job;
      }
    } else {
      // Fallback for older graph.json without crud.steps
      crud.members.forEach((mem, m) => {
        if (!['job', 'proc'].includes(mem.kind)) return;
        const byStep = new Map();
        for (const [, s, letters, lines] of rowsOf.get(m) || []) {
          const uses = dispAt.get(m + ',' + s) || [];
          if (uses.length) {
            for (const u of uses) {
              const stepName = u[0] || '';
              if (!byStep.has(stepName)) byStep.set(stepName, new Map());
              const cellMap = byStep.get(stepName);
              const existing = cellMap.get(s) || {
                store: s, disp: '', disp_default: false, disps: [], letters: letters || '', risk: '', reasons: [],
              };
              const text = u[2] || u[3] || '';
              if (!u[2] && u[3]) existing.disp_default = true;
              if (text && !existing.disp.split(' / ').includes(text)) {
                existing.disp = existing.disp ? `${existing.disp} / ${text}` : text;
              }
              existing.disps.push({ dd: u[1], coded: u[2], effective: u[3], line: u[4] });
              cellMap.set(s, existing);
            }
          } else {
            if (!byStep.has('')) byStep.set('', new Map());
            byStep.get('').set(s, {
              store: s, disp: '', disp_default: false, disps: [], letters: letters || '', risk: '', reasons: [], lines,
            });
          }
        }
        // crud.cells holds the job's letters, not each step's: where more
        // than one step uses a store, which step did what is not known
        const stepsOf = new Map();
        for (const cellMap of byStep.values()) {
          for (const s of cellMap.keys()) stepsOf.set(s, (stepsOf.get(s) || 0) + 1);
        }
        const list = [];
        for (const [stepName, cellMap] of byStep) {
          for (const [s, cell] of cellMap) {
            if (stepsOf.get(s) > 1 && cell.letters) {
              cellMap.set(s, { ...cell, job_letters: cell.letters, letters: '' });
            }
          }
          list.push({ member: m, stepKey: `${m}:${stepName}`, job: '', step: stepName, proc: '', dd: '', program: '', program_ref: '', cells: cellMap });
        }
        if (list.length) jobSteps.set(m, list);
      });
    }

    const progRows = new Map();
    crud.members.forEach((mem, m) => {
      if (mem.kind !== 'program') return;
      const cellMap = new Map();
      for (const [, s, letters, lines] of rowsOf.get(m) || []) {
        cellMap.set(s, {
          store: s, disp: '', disp_default: false, disps: [], letters: letters || '', risk: '', reasons: [], lines,
        });
      }
      if (cellMap.size) {
        progRows.set(m, [{
          member: m, stepKey: `p${m}`, job: '', step: '', proc: '', dd: '', program: mem.name, program_ref: mem.ref, cells: cellMap,
        }]);
      }
    });
    return { jobSteps, progRows };
  }

  // built the first time the matrix is drawn, not when the map loads
  let stepData = null;
  const STEP_DATA = () => stepData || (stepData = allStepRows());

  function riskMatches(risk) {
    if (crudState.risk === 'all') return true;
    if (crudState.risk === 'red') return risk === 'red';
    return risk === 'red' || risk === 'yellow';
  }

  // the filtered matrix, kept while the filters stay the same: moving
  // between pages draws again without filtering again
  let modelKey = null;
  let modelCache = null;
  function filteredModel() {
    const key = JSON.stringify([crudState.query.trim().toUpperCase(), crudState.kind, crudState.rows, crudState.risk, crudState.procs]);
    if (key !== modelKey) {
      modelCache = buildModel();
      modelKey = key;
    }
    return modelCache;
  }

  function buildModel() {
    const q = crudState.query.trim().toUpperCase();
    const storeOk = (s) => crudState.kind === 'all' || crud.stores[s].kind === crudState.kind;
    const includeJobs = crudState.rows === 'all' || crudState.rows === 'job';
    const includeProgs = crudState.rows === 'all' || crudState.rows === 'program';

    const groups = [];
    const storeUsage = new Map();
    let redCount = 0;
    let yellowCount = 0;

    // program_ref -> stores a kept job step row already shows for it
    const shownUnderJobs = new Map();
    const addGroup = (m, rawRows, covered) => {
      const mem = crud.members[m];
      const keptRows = [];
      for (const r of rawRows) {
        const rowMatch = !q
          || mem.name.toUpperCase().includes(q)
          || r.step.toUpperCase().includes(q)
          || (r.job || '').toUpperCase().includes(q)
          || (r.proc || '').toUpperCase().includes(q)
          || (r.dd || '').toUpperCase().includes(q)
          || r.program.toUpperCase().includes(q);
        const keptCells = new Map();
        for (const [s, cell] of r.cells) {
          if (!storeOk(s)) continue;
          if (covered && covered.has(s)) continue;
          const st = crud.stores[s];
          const typeTxt = storeTypeLabel(st).toUpperCase();
          const storeMatch = !q || st.name.toUpperCase().includes(q) || typeTxt.includes(q);
          if (!rowMatch && !storeMatch) continue;
          if (cell.risk === 'red') redCount += 1;
          else if (cell.risk === 'yellow') yellowCount += 1;
          if (!riskMatches(cell.risk)) continue;
          keptCells.set(s, cell);
        }
        if (keptCells.size) {
          for (const s of keptCells.keys()) {
            storeUsage.set(s, (storeUsage.get(s) || 0) + 1);
            if (!covered && r.program_ref) push(shownUnderJobs, r.program_ref, s);
          }
          keptRows.push({ ...r, cells: keptCells });
        }
      }
      if (keptRows.length) {
        groups.push({ member: m, name: mem.name, kind: mem.kind, ref: mem.ref, rows: keptRows });
      }
    };

    crud.members.forEach((mem, m) => {
      // a PROC shows in the PROC column of the jobs that call it; on rows
      // of its own only when asked
      if (mem.kind === 'proc' && crudState.procs !== 'show') return;
      if (['job', 'proc'].includes(mem.kind) && includeJobs && STEP_DATA().jobSteps.has(m)) {
        addGroup(m, STEP_DATA().jobSteps.get(m), null);
      }
    });
    // In "all" mode, a program's cell a kept job step row already shows is
    // left out; one the filter hid under its job stays on the program's row.
    crud.members.forEach((mem, m) => {
      if (mem.kind === 'program' && includeProgs && STEP_DATA().progRows.has(m)) {
        const covered = crudState.rows === 'all' ? (shownUnderJobs.get(mem.ref) || new Set()) : new Set();
        addGroup(m, STEP_DATA().progRows.get(m), covered);
      }
    });
    groups.sort((a, b) => a.member - b.member);

    const stores = [...storeUsage.keys()].sort(
      (a, b) => (storeUsage.get(b) - storeUsage.get(a)) || crud.stores[a].name.localeCompare(crud.stores[b].name)
    );
    return { groups, stores, redCount, yellowCount };
  }

  function cellPlainText(cell) {
    if (!cell) return '';
    const parts = [];
    if (cell.disp) {
      parts.push(cell.disp);
    } else if ((cell.disps || []).length) {
      const cmds = [...new Set(cell.disps.map((d) => d.coded).filter(Boolean))];
      if (cmds.length) parts.push(cmds.join('; '));
    }
    if (cell.letters) parts.push([...cell.letters].join(', '));
    return parts.join(', ');
  }

  // the step as the matrix shows it: JOB.STEP in a deck of several jobs
  function stepLabel(row) {
    return row.jobTag && row.step ? `${row.jobTag}.${row.step}` : row.step;
  }

  const breakDots = (s) => h(s).replace(/\./g, '.<wbr>');

  function procTagHtml(row) {
    return row.proc ? `<span class="zl-crud-step-tag zl-crud-proc-tag" title="PROC ${SC.hk(row.proc)}">PROC ${h(row.proc)}</span>` : '';
  }

  function cellTooltip(group, row, store, cell) {
    const typeTxt = storeTypeLabel(store);
    const via = row.proc ? ` [PROC ${row.proc}]` : '';
    const who = row.step
      ? `${group.name}.${stepLabel(row)}${via}${row.program ? ` (${row.program})` : ''}`
      : group.name;
    const head = `${who} → ${store.name}${typeTxt ? ` [${typeTxt}]` : ''}`;
    const lines = [head];
    if ((cell.disps || []).length) {
      const ddText = cell.disps.map((d) => {
        const loc = d.dd ? `${d.dd}${d.line ? ` (line ${d.line})` : ''}` : (d.line ? `line ${d.line}` : '');
        let val;
        if (d.coded) val = d.effective && d.effective !== d.coded ? `${d.coded} (effective ${d.effective})` : d.coded;
        else if (d.inherited) val = 'no DISP coded: taken from the PROC DD (not expanded)';
        else val = `${d.effective} (no DISP coded: the JCL default)`;
        return loc ? `${loc}: ${val}` : val;
      }).join('; ');
      lines.push(`DISP: ${ddText}`);
    }
    if (cell.letters) {
      const known = validLetters(cell.letters);
      if (known.length) lines.push(`CRUD: ${known.map((x) => `${x} (${LETTERS[x]})`).join(', ')}`);
    } else if (cell.job_letters) {
      lines.push(`CRUD of the whole job (this map is older and does not say which step did what): ${[...cell.job_letters].join(', ')}`);
    } else if (cell.lines && cell.lines.length) {
      lines.push(`Lines: ${cell.lines.join(', ')}`);
    }
    for (const reason of cell.reasons || []) {
      lines.push(`${cell.risk === 'red' ? '⛔' : '⚠'} ${reason}`);
    }
    return lines.join('\n');
  }

  function cellInnerHtml(cell) {
    const pieces = [];
    if (cell.disp) {
      const cls = cell.disp_default ? 'zl-disp zl-disp-default' : 'zl-disp';
      pieces.push(`<span class="${cls}">${h(cell.disp)}</span>`);
    } else if ((cell.disps || []).length) {
      const firstCmd = (cell.disps.find((d) => d.coded) || {}).coded || 'SYSIN';
      const label = cell.letters ? 'SYSIN' : firstCmd.replace(/^IDCAMS\s+/, '');
      pieces.push(`<span class="zl-disp zl-disp-cmd">${h(label)}</span>`);
    }
    for (const ch of validLetters(cell.letters)) {
      pieces.push(`<span class="zl-crud-l zl-crud-${SC.hk(ch)}">${h(ch)}</span>`);
    }
    if (!pieces.length) return '';
    return `<span class="zl-crud-cell-inner">${pieces.join('<span class="zl-crud-sep">,</span>')}</span>`;
  }

  function renderCellTd(group, row, storeIdx, cell) {
    if (!cell) return '<td class="zl-crud-cell"></td>';
    const store = crud.stores[storeIdx];
    const riskCls = cell.risk === 'red' ? ' zl-crud-risk-red' : (cell.risk === 'yellow' ? ' zl-crud-risk-yellow' : '');
    const title = cellTooltip(group, row, store, cell);
    return `<td class="zl-crud-cell${riskCls}" title="${SC.hk(title)}">${cellInnerHtml(cell)}</td>`;
  }

  function progHtml(row) {
    if (!row.program) return '<span class="zl-cell-muted">—</span>';
    if (row.program_ref) {
      return `<button type="button" class="zl-crud-btn" data-prog="${SC.hk(row.program_ref)}" title="${SC.hk(row.program_ref.slice(2))}: click for the impact of a change">${h(row.program)}</button>`;
    }
    return `<span class="zl-crud-prog-util" title="Utility / external program">${h(row.program)}</span>`;
  }

  function csv() {
    const { groups, stores } = filteredModel();
    // quoted, and a label a spreadsheet would read as a formula kept as text
    const q = (x) => `"${String(x).replace(/^[=+\-@\t\r]/, "'$&").replace(/"/g, '""')}"`;
    const lines = [];
    if (crudState.axis === 'dataset') {
      const cols = [];
      for (const g of groups) {
        for (const r of g.rows) {
          const colLabel = r.step
            ? `${g.name} / ${stepLabel(r)}${r.proc ? ` [PROC ${r.proc}]` : ''} (${r.program || '?'})${r.dd ? ` ${r.dd}` : ''}`
            : g.name;
          cols.push({ label: colLabel, cells: r.cells });
        }
      }
      lines.push(['store', 'kind', 'dataset_type', ...cols.map((c) => c.label)].map(q).join(','));
      for (const s of stores) {
        const st = crud.stores[s];
        lines.push([st.name, st.kind, storeTypeLabel(st), ...cols.map((c) => {
          const cell = c.cells.get(s);
          const txt = cellPlainText(cell);
          return cell?.risk ? `${txt} [${cell.risk.toUpperCase()}]` : txt;
        })].map(q).join(','));
      }
    } else {
      lines.push([
        'job_or_member', 'kind', 'proc', 'step', 'program', 'dd',
        ...stores.map((s) => {
          const st = crud.stores[s];
          const t = storeTypeLabel(st);
          return t ? `${st.name} [${t}]` : st.name;
        }),
      ].map(q).join(','));
      for (const g of groups) {
        for (const r of g.rows) {
          lines.push([
            g.name, g.kind, r.proc || '', stepLabel(r), r.program, r.dd || '',
            ...stores.map((s) => {
              const cell = r.cells.get(s);
              const txt = cellPlainText(cell);
              return cell?.risk ? `${txt} [${cell.risk.toUpperCase()}]` : txt;
            }),
          ].map(q).join(','));
        }
      }
    }
    const blob = new Blob([lines.join('\r\n') + '\r\n'], { type: 'text/csv' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `${(G.project?.name || 'map').replace(/[^A-Za-z0-9_.-]+/g, '-')}-crud.csv`;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
  }

  // how many rows from each row on belong to the same step (its PROC, Step
  // and Program cells span them)
  function stepRuns(rows) {
    const spans = rows.map(() => 0);
    for (let i = 0; i < rows.length;) {
      let j = i + 1;
      while (j < rows.length && rows[j].stepKey === rows[i].stepKey) j += 1;
      spans[i] = j - i;
      i = j;
    }
    return spans;
  }

  // the [group, row] pairs of a page, grouped again by member; a step cut
  // by the page break shows its PROC, Step and Program cells on both pages
  function regroup(pairs) {
    const out = [];
    for (const [g, r] of pairs) {
      const last = out[out.length - 1];
      if (last && last.member === g.member) last.rows.push(r);
      else out.push({ ...g, rows: [r] });
    }
    return out;
  }

  function renderJobFocusedTable(groups, stores, api) {
    const cols = api.pageOf(stores.length, crudState.colPage, MAX_COLS);
    crudState.colPage = cols.page;
    const shown = stores.slice(cols.start, cols.end);
    const visible = new Set(shown);
    const heads = headers(shown);
    const flat = [];
    let memberTotal = 0;
    let stepTotal = 0;
    for (const g of groups) {
      const rows = g.rows.filter((r) => [...r.cells.keys()].some((s) => visible.has(s)));
      if (rows.length) {
        memberTotal += 1;
        stepTotal += new Set(rows.map((r) => r.stepKey)).size;
        for (const r of rows) flat.push([g, r]);
      }
    }
    const pg = api.pageOf(flat.length, crudState.rowPage, ROWS_PER_PAGE);
    crudState.rowPage = pg.page;
    const shownGroups = regroup(flat.slice(pg.start, pg.end));
    const colHead = shown.map((s) => {
      const st = crud.stores[s];
      const t = storeTypeLabel(st);
      const tip = `${st.name} (${t || st.kind}): click for the impact of a change`;
      return `<th class="zl-crud-col" scope="col" data-col="${s}"><button type="button" class="zl-crud-btn" data-store="${s}" title="${SC.hk(tip)}">${h(heads.get(s))}</button>${grip(`c:${s}`)}</th>`;
    }).join('');
    const typeHead = shown.map((s) => `<th class="zl-crud-type-hdr">${typeBadgeHtml(crud.stores[s])}</th>`).join('');
    const body = shownGroups.map((g) => {
      const spans = stepRuns(g.rows);
      return g.rows.map((r, idx) => {
        const groupCls = idx === 0 ? ' class="zl-crud-group-start"' : '';
        const kindTag = g.kind === 'proc' ? 'PROC' : (g.kind === 'job' ? 'job' : '');
        const jobTd = idx === 0
          ? `<th class="zl-crud-job-cell zl-crud-pin-job" rowspan="${g.rows.length}" scope="rowgroup"><button type="button" class="zl-crud-btn" data-member="${g.member}" title="${SC.hk(g.ref.slice(2))}: click for the impact of a change">${h(g.name)}${kindTag ? `<span class="zl-crud-kind-tag">${kindTag}</span>` : ''}</button></th>`
          : '';
        const span = spans[idx];
        const rs = span > 1 ? ` rowspan="${span}"` : '';
        const stepTds = span
          ? `<th class="zl-crud-step-cell zl-crud-pin-proc"${rs} title="${SC.hk(r.proc ? `PROC ${r.proc}` : 'no PROC')}">${r.proc ? h(r.proc) : '<span class="zl-cell-muted">—</span>'}</th>`
            + `<th class="zl-crud-step-cell zl-crud-pin-step" scope="row"${rs} title="${SC.hk(stepLabel(r) || '—')}">${h(stepLabel(r) || '—')}</th>`
            + `<th class="zl-crud-prog-cell zl-crud-pin-prog"${rs}>${progHtml(r)}</th>`
          : '';
        const ddTd = `<th class="zl-crud-dd-cell zl-crud-pin-dd" title="${SC.hk(r.dd ? `DD ${r.dd}` : 'no DD: tables, segments, control cards')}">${r.dd ? h(r.dd) : '<span class="zl-cell-muted">—</span>'}</th>`;
        const cells = shown.map((s) => renderCellTd(g, r, s, r.cells.get(s))).join('');
        return `<tr${groupCls}>${jobTd}${stepTds}${ddTd}${cells}</tr>`;
      }).join('');
    }).join('');
    const corner = (key, label) => `<th class="zl-crud-corner zl-crud-pin-${key}" scope="col">${label}${grip(key)}</th>`;
    return {
      empty: !flat.length,
      countText: `${memberTotal} ${memberTotal === 1 ? 'member' : 'members'} · ${stepTotal} ${stepTotal === 1 ? 'step' : 'steps'} · ${stores.length} stores${cols.pages > 1 ? ` (stores ${cols.start + 1}–${cols.end} in this view)` : ''}`,
      colPager: api.pagerHtml('zl-crud-cols', cols, stores.length, 'stores (columns)'),
      rowPager: api.pagerHtml('zl-crud-rows', pg, flat.length, 'rows'),
      html: `<table class="zl-crud-table"><thead><tr>${corner('job', 'Job / Member')}${corner('proc', 'PROC')}${corner('step', 'Step')}${corner('prog', 'Program')}${corner('dd', 'DD')}${colHead}</tr><tr><th class="zl-crud-subhdr zl-crud-pin-job" colspan="5" scope="row">Dataset type</th>${typeHead}</tr></thead><tbody>${body}</tbody></table>`,
    };
  }

  function renderDatasetFocusedTable(groups, stores, api) {
    const allCols = [];
    for (const g of groups) for (const r of g.rows) allCols.push([g, r]);
    const totalCols = allCols.length;
    const cols = api.pageOf(totalCols, crudState.colPage, MAX_COLS);
    crudState.colPage = cols.page;
    const pageCols = allCols.slice(cols.start, cols.end);
    const shownGroups = regroup(pageCols);
    const shownCols = pageCols.map(([group, row]) => ({ group, row }));
    const used = new Set();
    for (const { row } of shownCols) for (const s of row.cells.keys()) used.add(s);
    const visibleStores = stores.filter((s) => used.has(s));
    const pg = api.pageOf(visibleStores.length, crudState.rowPage, ROWS_PER_PAGE);
    crudState.rowPage = pg.page;
    const pageStores = visibleStores.slice(pg.start, pg.end);
    const groupHead = shownGroups.map((g) => {
      const kindTag = g.kind === 'proc' ? 'PROC' : (g.kind === 'job' ? 'job' : '');
      return `<th class="zl-crud-group-col" colspan="${g.rows.length}" scope="colgroup"><button type="button" class="zl-crud-btn" data-member="${g.member}" title="${SC.hk(g.ref.slice(2))}: click for the impact of a change">${h(g.name)}${kindTag ? `<span class="zl-crud-kind-tag">${kindTag}</span>` : ''}</button></th>`;
    }).join('');
    const stepHead = shownCols.map(({ row }, i) => `<th class="zl-crud-col zl-crud-step-col" scope="col" data-col="r${i}"><span class="zl-crud-step-tag">${h(stepLabel(row) || '—')}</span>${procTagHtml(row)}${progHtml(row)}${row.dd ? `<span class="zl-crud-step-tag">DD ${h(row.dd)}</span>` : ''}${grip(`c:r${i}`)}</th>`).join('');
    const body = pageStores.map((s) => {
      const st = crud.stores[s];
      const t = storeTypeLabel(st);
      const tip = `${st.name} (${t || st.kind}): click for the impact of a change`;
      const cells = shownCols.map(({ group, row }) => renderCellTd(group, row, s, row.cells.get(s))).join('');
      return `<tr><th class="zl-crud-ds-cell zl-crud-pin-ds" scope="row"><button type="button" class="zl-crud-btn" data-store="${s}" title="${SC.hk(tip)}">${breakDots(st.name)}</button></th><td class="zl-crud-type-cell zl-crud-pin-type">${typeBadgeHtml(st)}</td>${cells}</tr>`;
    }).join('');
    return {
      empty: !visibleStores.length,
      countText: `${stores.length} stores · ${groups.length} ${groups.length === 1 ? 'member' : 'members'} · ${totalCols} ${totalCols === 1 ? 'step' : 'steps'}${cols.pages > 1 ? ` (steps ${cols.start + 1}–${cols.end} in this view)` : ''}`,
      colPager: api.pagerHtml('zl-crud-cols', cols, totalCols, 'steps (columns)'),
      rowPager: api.pagerHtml('zl-crud-rows', pg, visibleStores.length, 'stores (rows)'),
      html: `<table class="zl-crud-table"><thead><tr><th class="zl-crud-corner zl-crud-pin-ds" rowspan="2" scope="col">Dataset / Store${grip('ds')}</th><th class="zl-crud-corner zl-crud-pin-type" rowspan="2" scope="col">Type${grip('type')}</th>${groupHead}</tr><tr>${stepHead}</tr></thead><tbody>${body}</tbody></table>`,
    };
  }

  function renderCrud(main, api) {
    const kinds = { all: crud.stores.length, dataset: 0, table: 0, ims_segment: 0 };
    for (const s of crud.stores) kinds[s.kind] = (kinds[s.kind] || 0) + 1;
    const segBtn = (group, key, label, title = '') => {
      const active = crudState[group] === key;
      let tone = '';
      if (active) {
        if (group === 'risk' && key === 'warn') tone = ' is-warn';
        else if (group === 'risk' && key === 'red') tone = ' is-danger';
        else if (((group === 'kind' || group === 'rows') && key !== 'all') || (group === 'procs' && key === 'show')) tone = ' is-filtered';
      }
      const tip = title ? ` title="${SC.hk(title)}"` : '';
      return `<button type="button" class="zl-crud-seg-btn${active ? ' active' : ''}${tone}" data-${group}="${key}" aria-pressed="${active ? 'true' : 'false'}"${tip}>${label}</button>`;
    };
    const fgroup = (label, ariaLabel, body) => `<div class="zl-crud-fgroup"><span class="zl-crud-flabel">${label}</span><div class="zl-crud-seg" role="group" aria-label="${SC.hk(ariaLabel)}">${body}</div></div>`;
    const rulesOpen = !!crudState.rulesOpen;
    main.innerHTML = `
      <div class="zl-page zl-crud-page">
        <header class="zl-page-hdr">
          <div>
            <h1>CRUD Matrix</h1>
            <p>Which job step, program or utility creates, reads, updates or deletes which dataset, table or IMS segment, alongside JCL DISP and hazard checks</p>
          </div>
          <div class="zl-crud-hdr-actions">
            ${api.searchBoxHtml('zl-crud-search', 'Job, step, program, dataset...', crudState.query)}
            <button type="button" class="zl-back-btn" id="zl-crud-csv">Download CSV</button>
          </div>
        </header>
        <div class="zl-crud-toolbar">
          ${fgroup('Focus', 'Matrix orientation',
            segBtn('axis', 'job', 'Job', 'Job-focused: jobs and steps as rows, stores as columns')
            + segBtn('axis', 'dataset', 'Dataset', 'Dataset-focused: stores as rows, job steps as columns'))}
          ${fgroup('Store', 'Store type',
            segBtn('kind', 'all', `All (${kinds.all})`, 'All store types')
            + segBtn('kind', 'dataset', `Datasets (${kinds.dataset})`, 'Datasets and VSAM files')
            + segBtn('kind', 'table', `DB2 (${kinds.table})`, 'DB2 tables')
            + segBtn('kind', 'ims_segment', `IMS (${kinds.ims_segment})`, 'IMS segments'))}
          ${fgroup('Scope', 'Row scope',
            segBtn('rows', 'all', 'All', 'Jobs and programs')
            + segBtn('rows', 'job', 'Jobs &amp; PROCs', 'Jobs and PROCs only')
            + segBtn('rows', 'program', 'Programs', 'Standalone programs only'))}
          ${fgroup('Risk', 'Hazard risk',
            segBtn('risk', 'all', 'All', 'All cells')
            + segBtn('risk', 'warn', 'Warnings', 'Warnings and dangers (yellow & red)')
            + segBtn('risk', 'red', 'Dangers', 'Dangers only (red)'))}
          ${fgroup('PROCs', 'PROC display',
            segBtn('procs', 'hide', 'In jobs', 'Show PROCs inside the jobs that call them')
            + segBtn('procs', 'show', 'Separate rows', 'Show PROCs on rows of their own too'))}
        </div>
        <div class="zl-crud-legend">
          ${Object.entries(LETTERS).map(([k, v]) => `<span class="zl-crud-legend-key">${letterChips(k)} ${h(v)}</span>`).join('')}
          <span class="zl-crud-legend-key" title="Jobs: the DISP their DDs code (hover for the steps)"><span class="zl-disp">DISP</span> JCL disposition</span>
          <button type="button" class="zl-crud-rules-btn" id="zl-crud-rules-btn" aria-expanded="${rulesOpen ? 'true' : 'false'}" aria-controls="zl-crud-rules-panel">
            <span class="zl-crud-risk-dot zl-crud-risk-dot-red" aria-hidden="true"></span>
            <span class="zl-crud-risk-dot zl-crud-risk-dot-yellow" aria-hidden="true"></span>
            <span>Hazard rules ?</span>
          </button>
          <span id="zl-crud-count" class="zl-crud-count" aria-live="polite"></span>
        </div>
        <div class="zl-crud-rules-panel" id="zl-crud-rules-panel"${rulesOpen ? '' : ' hidden'}>
          <div><span class="zl-disp">DISP</span> Jobs: the DISP their DDs code (hover for the steps)</div>
          <div><span class="zl-crud-risk-dot zl-crud-risk-dot-red"></span><strong>Red:</strong> C/U/D with SHR (not VSAM or a library member), R on NEW, MOD on PDS member</div>
          <div><span class="zl-crud-risk-dot zl-crud-risk-dot-yellow"></span><strong>Yellow:</strong> C/U/D with SHR on VSAM (SHAREOPTIONS) or a library member, R-only with OLD/MOD, MOD on VSAM, NEW,CATLG w/o abend DELETE</div>
        </div>
        <div id="zl-crud-colpager"></div>
        <div class="zl-crud-wrap" id="zl-crud-wrap"></div>
        <div id="zl-crud-rowpager"></div>
        <div class="zl-empty" id="zl-crud-empty" aria-live="polite" hidden>Nothing matches the filter.</div>
      </div>`;
    const wrap = main.querySelector('#zl-crud-wrap');
    function draw() {
      const { groups, stores, redCount, yellowCount } = filteredModel();
      const rendered = crudState.axis === 'dataset'
        ? renderDatasetFocusedTable(groups, stores, api)
        : renderJobFocusedTable(groups, stores, api);
      main.querySelector('#zl-crud-empty').hidden = !rendered.empty;
      wrap.hidden = rendered.empty;
      const colPager = main.querySelector('#zl-crud-colpager');
      const rowPager = main.querySelector('#zl-crud-rowpager');
      colPager.innerHTML = rendered.empty ? '' : rendered.colPager;
      rowPager.innerHTML = rendered.empty ? '' : rendered.rowPager;
      api.bindPager(colPager, 'zl-crud-cols', (n) => { crudState.colPage = n; crudState.rowPage = 1; draw(); });
      api.bindPager(rowPager, 'zl-crud-rows', (n) => { crudState.rowPage = n; draw(); wrap.scrollTop = 0; });
      const riskSummary = (redCount || yellowCount) ? ` · ${redCount} red · ${yellowCount} yellow` : '';
      main.querySelector('#zl-crud-count').textContent = rendered.countText + riskSummary;
      wrap.innerHTML = rendered.html;
      applyWidths();
      wrap.querySelectorAll('[data-grip]').forEach((el) => {
        el.addEventListener('mousedown', (ev) => startResize(ev, el.dataset.grip, el.parentElement));
        el.addEventListener('click', (ev) => ev.stopPropagation());
      });
      wrap.querySelectorAll('[data-member]').forEach((el) => el.addEventListener('click', () => { impactState.target = crud.members[+el.dataset.member].ref; api.setView('impact'); }));
      wrap.querySelectorAll('[data-store]').forEach((el) => el.addEventListener('click', () => { impactState.target = +el.dataset.store; api.setView('impact'); }));
      wrap.querySelectorAll('[data-prog]').forEach((el) => el.addEventListener('click', () => { impactState.target = el.dataset.prog; api.setView('impact'); }));
    }
    const firstPage = () => { crudState.rowPage = 1; crudState.colPage = 1; };
    // a search still waiting for the pause in typing is taken before a pill
    // or Download CSV acts, so neither works on the text before it
    const takeTyped = () => {
      const typed = main.querySelector('#zl-crud-search')?.value;
      if (typeof typed !== 'string' || typed === crudState.query) return false;
      crudState.query = typed;
      firstPage();
      return true;
    };
    api.bindSearchBox('zl-crud-search', (val) => { crudState.query = val; firstPage(); draw(); }, 200);
    const bindSeg = (group) => {
      main.querySelectorAll(`[data-${group}]`).forEach((b) => b.addEventListener('click', () => {
        const val = b.dataset[group];
        takeTyped();
        crudState[group] = val;
        firstPage();
        renderCrud(main, api);
        const safeVal = typeof CSS !== 'undefined' && CSS.escape ? CSS.escape(val) : val;
        main.querySelector?.(`[data-${group}="${safeVal}"]`)?.focus?.();
      }));
    };
    ['axis', 'kind', 'rows', 'risk', 'procs'].forEach(bindSeg);
    const rulesBtn = main.querySelector('#zl-crud-rules-btn');
    const rulesPanel = main.querySelector('#zl-crud-rules-panel');
    rulesBtn?.addEventListener('click', () => {
      crudState.rulesOpen = !crudState.rulesOpen;
      rulesPanel.hidden = !crudState.rulesOpen;
      rulesBtn.setAttribute?.('aria-expanded', String(crudState.rulesOpen));
    });
    main.querySelector('#zl-crud-csv').addEventListener('click', () => {
      if (takeTyped()) draw();
      csv();
    });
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

  // top copybooks, datasets/stores, and programs/jobs ranked by blast radius
  // for the Impact view's empty state (computed lazily once)
  let starterCache = null;
  function highestBlastRadius() {
    if (starterCache) return starterCache;
    const routeCounts = new Map();
    for (const r of G.routes || []) {
      if (r.f) routeCounts.set(r.f, (routeCounts.get(r.f) || 0) + 1);
    }
    const rank = (candidates, limit = 6) => {
      const top = candidates
        .filter((c) => c.score > 0)
        .sort((a, b) => (b.score - a.score) || a.name.localeCompare(b.name))
        .slice(0, 12);
      const scored = [];
      for (const c of top) {
        const res = impactOf(c.target);
        if (res && res.total > 0) {
          scored.push({ target: c.target, name: c.name, note: c.note, total: res.total, title: c.title });
        }
      }
      scored.sort((a, b) => (b.total - a.total) || a.name.localeCompare(b.name));
      return scored.slice(0, limit);
    };
    const copyCandidates = [];
    const progCandidates = [];
    for (const f of G.files || []) {
      if (COPIED_KINDS.includes(f.kind)) {
        copyCandidates.push({
          target: 'f:' + f.p,
          name: f.name,
          note: f.kind,
          title: f.p,
          score: includers.get(f.p)?.size || 0,
        });
      } else if (['program', 'job', 'proc'].includes(f.kind)) {
        const isRunner = ['job', 'proc'].includes(f.kind);
        const score = (callers.get(f.p)?.size || 0)
          + (changes.get(f.p)?.size || 0)
          + (routeCounts.get(f.p) || 0)
          + (isRunner ? (callees.get(f.p)?.size || 0) : 0);
        progCandidates.push({
          target: 'f:' + f.p,
          name: f.name,
          note: f.kind,
          title: f.p,
          score,
        });
      }
    }
    const storeCandidates = crud.stores.map((s, i) => ({
      target: i,
      name: s.name,
      note: s.kind.replace('_', ' '),
      title: `${s.name} (${storeTypeLabel(s) || s.kind.replace('_', ' ')})`,
      score: (writers.get(i)?.size || 0) + (readers.get(i)?.size || 0),
    }));
    starterCache = [
      { key: 'copybooks', title: 'Copybooks & Maps', subtitle: 'Most widely copied — click to trace', items: rank(copyCandidates) },
      { key: 'stores', title: 'Datasets & Stores', subtitle: 'Most read and updated — click to trace', items: rank(storeCandidates) },
      { key: 'programs', title: 'Programs & Jobs', subtitle: 'Highest downstream reach — click to trace', items: rank(progCandidates) },
    ].filter((sec) => sec.items.length > 0);
    return starterCache;
  }

  function impactPickerOptions(options, query) {
    const q = String(query || '').trim().toUpperCase();
    if (!q) {
      return options.slice(0, MAX_PICKER_OPTIONS)
        .map((o) => `<option value="${SC.hk(o.label)}"></option>`)
        .join('');
    }
    const prefix = [];
    const rest = [];
    for (const o of options) {
      const name = String(o.name || '').toUpperCase();
      const label = o.label.toUpperCase();
      if (name.startsWith(q) || label.startsWith(q)) {
        prefix.push(o);
        if (prefix.length >= MAX_PICKER_OPTIONS) break;
      } else if (label.includes(q) && rest.length < MAX_PICKER_OPTIONS) {
        rest.push(o);
      }
    }
    return [...prefix, ...rest].slice(0, MAX_PICKER_OPTIONS)
      .map((o) => `<option value="${SC.hk(o.label)}"></option>`)
      .join('');
  }

  function renderImpact(main, api) {
    const options = choices();
    const optionByTarget = new Map(options.map((o) => [o.target, o]));
    const current = optionByTarget.get(impactState.target);
    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Impact of a change</h1>
            <p>Pick a program, copybook, job or store to see what a change to it may reach</p>
          </div>
        </header>
        <div class="zl-impact-pick">
          <div class="zl-search-wrap">
            ${SEARCH_ICON}
            <input id="zl-impact-input" class="zl-search-input" list="zl-impact-list" placeholder="Search program, copybook, job, or store..." value="${SC.hk(current ? current.label : '')}" autocomplete="off" spellcheck="false" aria-label="Pick a program, copybook, job, or store to analyze impact">
          </div>
          <datalist id="zl-impact-list">${impactPickerOptions(options, '')}</datalist>
          <button type="button" class="zl-back-btn" id="zl-impact-map" hidden>Show on map</button>
          <button type="button" class="zl-back-btn" id="zl-impact-clear" hidden>Clear</button>
        </div>
        <div id="zl-impact-out"></div>
      </div>`;
    const out = main.querySelector('#zl-impact-out');
    const mapBtn = main.querySelector('#zl-impact-map');
    const clearBtn = main.querySelector('#zl-impact-clear');
    const input = main.querySelector('#zl-impact-input');
    const listEl = main.querySelector('#zl-impact-list');
    let listTimer = null;
    const syncList = (query) => {
      if (listEl) listEl.innerHTML = impactPickerOptions(options, query);
    };
    function draw() {
      const pick = optionByTarget.get(impactState.target);
      const result = pick ? impactOf(pick.target) : null;
      mapBtn.hidden = !result || !result.total || !collectMapItems(result).items.length;
      clearBtn.hidden = !pick && !String(input.value || '').trim();
      if (!result) {
        const starters = highestBlastRadius();
        const starterHtml = starters.length
          ? `<div class="zl-impact-section-hdr"><h2>Highest blast radius</h2><span>Click any item to see what a change reaches</span></div>
             <div class="zl-impact-groups">${starters.map((sec) => `<section class="zl-impact-group"><h2>${h(sec.title)}</h2><p>${h(sec.subtitle)}</p>${sec.items.map((it) => {
               const attr = typeof it.target === 'number' ? `data-pick-store="${it.target}"` : `data-pick-member="${SC.hk(it.target)}"`;
               return `<button type="button" class="zl-impact-item" ${attr} title="${SC.hk(it.title)}"><span>${h(it.name)}</span><span class="zl-impact-count-pill">${it.total} ${it.total === 1 ? 'item' : 'items'}</span></button>`;
             }).join('')}</section>`).join('')}</div>`
          : '';
        out.innerHTML = `<p class="zl-cell-muted" style="margin-top:14px">Callers, the jobs and transactions that run them, the data it changes and who reads that next. Only what the scan resolved: dynamic calls it could not follow are not counted.</p>${starterHtml}`;
        out.querySelectorAll('[data-pick-member], [data-pick-store]').forEach((el) => {
          el.addEventListener('click', () => {
            const target = 'pickStore' in el.dataset ? +el.dataset.pickStore : el.dataset.pickMember;
            impactState.target = target;
            const chosen = optionByTarget.get(target);
            if (chosen) input.value = chosen.label;
            syncList('');
            draw();
          });
        });
        return;
      }
      if (!result.total) {
        out.innerHTML = `<p class="zl-impact-summary" style="margin-top:16px">Nothing on the map depends on <b class="zl-impact-target">${breakDots(result.target.name)}</b>.</p>`;
        return;
      }
      out.innerHTML = `<p class="zl-impact-summary" style="margin-top:16px">A change to <b class="zl-impact-target">${breakDots(result.target.name)}</b> may reach ${result.total} ${result.total === 1 ? 'item' : 'items'}.</p>
        <div class="zl-impact-groups">${result.groups.map((g) => `<section class="zl-impact-group"><h2>${h(g.label)}</h2><p>${g.total}${g.total > g.items.length ? `, the first ${g.items.length} listed` : ''}</p>
          ${g.items.map((it) => (it.ref && SC.exists(it.ref)
            ? `<button type="button" class="zl-impact-item" data-ref="${SC.hk(it.ref)}" title="${SC.hk(it.ref || it.name)}"><span>${h(it.name)}</span><span>${h(it.note.replace('_', ' '))}</span></button>`
            : `<div class="zl-impact-item zl-impact-item-static" title="${SC.hk(it.ref || it.name)}"><span>${h(it.name)}</span><span>${h(it.note.replace('_', ' '))}</span></div>`)).join('')}</section>`).join('')}</div>`;
      out.querySelectorAll('[data-ref]').forEach((el) => el.addEventListener('click', () => api.openInMap(el.dataset.ref)));
      mapBtn.onclick = () => showOnMap(result, () => api.setView('map', { skipFit: true }));
    }
    const commitInput = () => {
      clearTimeout(listTimer);
      const trimmed = String(input.value || '').trim();
      const pick = pickOption(options, input.value);
      // no match, or a name several items share: drop the last answer
      impactState.target = pick ? pick.target : null;
      draw();
      if (!pick && trimmed) {
        out.innerHTML = `<p class="zl-impact-summary" style="margin-top:16px">No single item is named ${breakDots(trimmed)}: pick one from the list.</p>`;
      }
    };
    input.addEventListener('change', commitInput);
    input.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        commitInput();
      }
    });
    input.addEventListener('input', (ev) => {
      const trimmed = String(input.value || '').trim();
      clearBtn.hidden = !optionByTarget.get(impactState.target) && !trimmed;
      clearTimeout(listTimer);
      if (!trimmed) {
        impactState.target = null;
        draw();
        syncList('');
        return;
      }
      if ((ev?.inputType === 'insertReplacementText' || ev?.inputType === undefined) && pickOption(options, input.value)) {
        commitInput();
        return;
      }
      listTimer = setTimeout(() => {
        if (input.isConnected === false) return;
        syncList(input.value);
      }, 100);
    });
    clearBtn?.addEventListener('click', () => {
      clearTimeout(listTimer);
      impactState.target = null;
      input.value = '';
      syncList('');
      draw();
      input.focus?.();
    });
    draw();
  }

  window.ZL_EXTRA_VIEWS = Object.assign(window.ZL_EXTRA_VIEWS || {}, { crud: renderCrud, impact: renderImpact });
  window.ZL_OPEN_IMPACT = (target) => {
    impactState.target = canon(target);
    window.ZL_SHOW_VIEW?.('impact');
  };
  window.ZL_OPEN_CRUD = (query) => {
    crudState.query = String(query || '');
    crudState.kind = 'all';
    crudState.rows = 'all';
    crudState.risk = 'all';
    crudState.rowPage = 1;
    crudState.colPage = 1;
    window.ZL_SHOW_VIEW?.('crud');
  };
  // the shell drew its first view before this file ran: draw ours if asked for
  const first = location.hash.match(/^#view=(crud|impact)$/);
  if (first) window.ZL_SHOW_VIEW?.(first[1]);
  window.ZL_IMPACT = impactOf;
})();
