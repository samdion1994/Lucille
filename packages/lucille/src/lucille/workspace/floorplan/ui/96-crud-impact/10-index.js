// lucille: shared CRUD matrix and Impact analysis index (impact.py's _Index).
//
// graph.crud (crud.py) says which program or job creates, reads, updates or
// deletes which dataset, DB2 table or IMS segment, plus per-step grouped
// job/program/DISP/CRUD/risk details and dataset types.
// The impact walk is impact.py's, step for step (lu floorplan query <map> impact).
(() => {
  'use strict';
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
    for (const [groupKey, label] of GROUPS) {
      const list = (groups[groupKey] || []).slice().sort((a, b) => a.name.localeCompare(b.name) || a.ref.localeCompare(b.ref));
      if (list.length) out.push({ key: groupKey, label, total: list.length, items: list.slice(0, MAX_ITEMS) });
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

  window.ZL_CRUD = {
    SC,
    G,
    h,
    crud,
    files,
    kindOf,
    nameOf,
    LETTERS,
    validLetters,
    MAX_ITEMS,
    MEMBER_KINDS,
    COPIED_KINDS,
    push,
    moves,
    callers,
    callees,
    includers,
    changes,
    writers,
    readers,
    rowsOf,
    colsOf,
    gdgGroups,
    siblingsOf,
    dispAt,
    memberIndex,
    storeIndex,
    cardStores,
    canon,
    closure,
    runBy,
    impactOf,
    walk,
    collectMapItems,
    showOnMap,
  };
})();
