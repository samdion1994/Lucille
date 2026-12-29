// lucille: Data Lineage graph model, traversal (Tarjan SCC + BFS), and store lookup.
// Initializes window.ZL_LINEAGE shared by sibling modules under ui/97-lineage/.
(() => {
  'use strict';

  const SC = window.Floorplan;
  if (!SC) return;
  const G = SC.graph || {};
  const { h, hk } = SC;
  const data = G.lineage || { stores: [], edges: [] };
  const stores = Array.isArray(data.stores) ? data.stores : [];
  const edges = Array.isArray(data.edges) ? data.edges : [];

  const KIND_META = {
    dataset: { label: 'Dataset', short: 'DS', group: 'dataset', color: '#a0bdf8', bg: 'rgba(140, 170, 238, .14)' },
    vsam: { label: 'VSAM', short: 'VSAM', group: 'vsam', color: '#babbf1', bg: 'rgba(186, 187, 241, .18)' },
    db2_table: { label: 'DB2', short: 'DB2', group: 'db2', color: '#e5c890', bg: 'rgba(229, 200, 144, .18)' },
    ims_segment: { label: 'IMS', short: 'IMS', group: 'ims', color: '#a6d189', bg: 'rgba(166, 209, 137, .16)' },
    ims_db: { label: 'IMS DB', short: 'IMS', group: 'ims', color: '#a6d189', bg: 'rgba(166, 209, 137, .16)' },
    cics_file: { label: 'CICS', short: 'CICS', group: 'cics', color: '#8cd3c9', bg: 'rgba(129, 200, 190, .14)' },
  };
  const VIA_LABELS = {
    batch_program: 'Batch program',
    jcl_utility: 'JCL utility',
    program: 'Program / Online',
    cobol_sort: 'COBOL SORT',
    ddl_view: 'DB2 DDL view',
    idcams_aix: 'IDCAMS AIX',
  };
  const kindMeta = (k) => KIND_META[k] || KIND_META.dataset;

  // the most stores the picker offers at once (the ones the text matches)
  const MAX_PICKER_OPTIONS = 100;

  // ---------- Adjacency index ----------
  const outEdges = new Map(); // storeIdx -> edge[]
  const inEdges = new Map(); // storeIdx -> edge[]
  for (const e of edges) {
    if (!outEdges.has(e.s)) outEdges.set(e.s, []);
    outEdges.get(e.s).push(e);
    if (!inEdges.has(e.t)) inEdges.set(e.t, []);
    inEdges.get(e.t).push(e);
  }

  // ---------- Lineage traversal (matches relations.py BFS) ----------
  // Strongly connected component of each store of the walked edges (Tarjan,
  // iterative): two stores share one when each reaches the other.
  function components(edgeList) {
    const adj = new Map();
    for (const e of edgeList) {
      if (!adj.has(e.s)) adj.set(e.s, []);
      if (!adj.has(e.t)) adj.set(e.t, []);
      adj.get(e.s).push(e.t);
    }
    const index = new Map();
    const low = new Map();
    const comp = new Map();
    const stack = [];
    const onStack = new Set();
    for (const root of adj.keys()) {
      if (index.has(root)) continue;
      const work = [[root, 0]];
      while (work.length) {
        const [node, i] = work.pop();
        if (i === 0) {
          index.set(node, index.size);
          low.set(node, index.get(node));
          stack.push(node);
          onStack.add(node);
        }
        const next = adj.get(node);
        if (i < next.length) {
          work.push([node, i + 1]);
          const nxt = next[i];
          if (!index.has(nxt)) work.push([nxt, 0]);
          else if (onStack.has(nxt)) low.set(node, Math.min(low.get(node), index.get(nxt)));
          continue;
        }
        if (low.get(node) === index.get(node)) {
          for (;;) {
            const member = stack.pop();
            onStack.delete(member);
            comp.set(member, index.get(node));
            if (member === node) break;
          }
        }
        if (work.length) {
          const parent = work[work.length - 1][0];
          low.set(parent, Math.min(low.get(parent), low.get(node)));
        }
      }
    }
    return comp;
  }

  // A store reached twice is expanded once (that ends the walk); an edge back
  // to a visited store is a cycle only when the two stores reach each other,
  // so a DAG that branches and joins again (A->B, A->C, C->B) shows none.
  function bfsDirection(startIdx, adj, upstream, maxDepth) {
    const depths = new Map([[startIdx, 0]]);
    const queue = [startIdx];
    const seenEdges = new Set();
    const collectedEdges = [];
    const revisits = [];
    while (queue.length) {
      const cur = queue.shift();
      const d = depths.get(cur);
      if (d >= maxDepth) continue;
      for (const e of adj.get(cur) || []) {
        const nxt = upstream ? e.s : e.t;
        if (!seenEdges.has(e)) {
          seenEdges.add(e);
          collectedEdges.push({ edge: e, hop: d + 1 });
        }
        if (depths.has(nxt)) {
          revisits.push(e);
          continue;
        }
        depths.set(nxt, d + 1);
        queue.push(nxt);
      }
    }
    const comp = components(collectedEdges.map((x) => x.edge));
    const cycles = [];
    const seenPairs = new Set();
    for (const e of revisits) {
      const key = `${e.s}->${e.t}`;
      if ((e.s === e.t || comp.get(e.s) === comp.get(e.t)) && !seenPairs.has(key)) {
        seenPairs.add(key);
        cycles.push([stores[e.s].name, stores[e.t].name]);
      }
    }
    const nodes = [];
    for (const [idx, depth] of depths) {
      if (depth > 0) nodes.push({ idx, depth });
    }
    nodes.sort((a, b) => a.depth - b.depth || stores[a.idx].name.localeCompare(stores[b.idx].name));
    return { nodes, edges: collectedEdges, cycles };
  }

  function computeLineage(centerIdx, direction, maxDepth) {
    const showUp = direction !== 'downstream';
    const showDown = direction !== 'upstream';
    const up = showUp ? bfsDirection(centerIdx, inEdges, true, maxDepth) : { nodes: [], edges: [], cycles: [] };
    const down = showDown ? bfsDirection(centerIdx, outEdges, false, maxDepth) : { nodes: [], edges: [], cycles: [] };
    const cycles = [...up.cycles, ...down.cycles];
    return { centerIdx, up, down, cycles };
  }

  // Store lookup by name. With a kind (a Resources card, a dataset panel)
  // only a store of that kind answers ('dataset' takes a VSAM too); with no
  // kind a bare name answers only when one store has it. A segment that more
  // than one DBD defines is stored as DBD.SEGMENT.
  const KIND_FAMILY = { dataset: ['dataset', 'vsam'], vsam: ['vsam', 'dataset'] };
  function findStoreIndexByName(name, kind) {
    const upper = String(name || '').trim().toUpperCase();
    if (!upper) return null;
    const kinds = kind ? (KIND_FAMILY[kind] || [kind]) : null;
    const fits = (s) => !kinds || kinds.includes(s.kind);
    let hits = [];
    stores.forEach((s, i) => { if (s.name.toUpperCase() === upper && fits(s)) hits.push(i); });
    if (!hits.length && (!kind || kind === 'ims_segment')) {
      // DB1.SEG names the bare SEG only DB1 defines (its dbd); a bare SEG
      // names DB1.SEG, how a segment two DBDs define is stored, when no bare
      // store has the name
      const dot = upper.lastIndexOf('.');
      if (dot > 0) {
        const dbd = upper.slice(0, dot), seg = upper.slice(dot + 1);
        stores.forEach((s, i) => { if (s.kind === 'ims_segment' && s.name.toUpperCase() === seg && [dbd, ''].includes(String(s.dbd || '').toUpperCase())) hits.push(i); });
      } else {
        stores.forEach((s, i) => { if (s.kind === 'ims_segment' && s.name.toUpperCase().endsWith('.' + upper)) hits.push(i); });
      }
    }
    if (kinds && hits.length > 1) {
      for (const k of kinds) {
        const same = hits.filter((i) => stores[i].kind === k);
        if (same.length) { hits = same; break; }
      }
    }
    return hits.length === 1 ? hits[0] : null;
  }

  // The picker's text for a store: its name, with its kind when another
  // store has the same name (the datalist options must differ).
  const nameCount = new Map();
  for (const s of stores) nameCount.set(s.name.toUpperCase(), (nameCount.get(s.name.toUpperCase()) || 0) + 1);
  function pickerValue(idx) {
    const s = stores[idx];
    return nameCount.get(s.name.toUpperCase()) > 1 ? `${s.name} [${kindMeta(s.kind).label}]` : s.name;
  }
  function findStoreIndexByPick(value) {
    const text = String(value || '').trim();
    if (!text) return null;
    const idx = stores.findIndex((_, i) => pickerValue(i) === text);
    return idx >= 0 ? idx : findStoreIndexByName(text);
  }

  // The picker's options: the stores whose name holds *query*, most connected
  // first, at most MAX_PICKER_OPTIONS of them (a list of every store slows
  // the page down on a large map).
  function pickerOptions(query) {
    const q = String(query || '').trim().toLowerCase();
    const hits = [];
    for (let i = 0; i < stores.length; i += 1) {
      if (!q || pickerValue(i).toLowerCase().includes(q)) hits.push(i);
    }
    hits.sort((a, b) => (((stores[b].in || 0) + (stores[b].out || 0)) - ((stores[a].in || 0) + (stores[a].out || 0))) || stores[a].name.localeCompare(stores[b].name));
    return hits.slice(0, MAX_PICKER_OPTIONS).map((i) => `<option value="${hk(pickerValue(i))}">${h(kindMeta(stores[i].kind).label)} (${stores[i].in || 0} in, ${stores[i].out || 0} out)</option>`).join('');
  }

  window.ZL_LINEAGE = {
    SC,
    G,
    h,
    hk,
    data,
    stores,
    edges,
    KIND_META,
    VIA_LABELS,
    KIND_FAMILY,
    kindMeta,
    MAX_PICKER_OPTIONS,
    outEdges,
    inEdges,
    components,
    bfsDirection,
    computeLineage,
    findStoreIndexByName,
    pickerValue,
    findStoreIndexByPick,
    pickerOptions,
  };
})();
