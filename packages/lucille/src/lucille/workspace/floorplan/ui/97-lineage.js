// lucille: Data Lineage view (graph.lineage, from lucille.workspace.floorplan.lineage).
//
// Lets the user pick any dataset, VSAM file, DB2 table or IMS segment/database and
// inspect its multi-hop predecessors (upstream inputs) and successors (downstream
// outputs) both as an interactive SVG flow diagram and as structured tables, with
// the mediating programs, jobs, steps and evidence clickable throughout.
(() => {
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

  // ---------- Adjacency index ----------
  const outEdges = new Map(); // storeIdx -> edge[]
  const inEdges = new Map(); // storeIdx -> edge[]
  for (const e of edges) {
    if (!outEdges.has(e.s)) outEdges.set(e.s, []);
    outEdges.get(e.s).push(e);
    if (!inEdges.has(e.t)) inEdges.set(e.t, []);
    inEdges.get(e.t).push(e);
  }

  // ---------- Styles ----------
  const style = document.createElement('style');
  style.textContent = `
.zl-lin-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin-bottom: 14px; }
.zl-lin-pick { position: relative; flex: 1 1 280px; min-width: 0; }
.zl-lin-pick-ico { position: absolute; left: 12px; top: 50%; transform: translateY(-50%); width: 15px; height: 15px; color: var(--text-3); pointer-events: none; }
.zl-lin-pick input { width: 100%; box-sizing: border-box; height: 36px; border-radius: 8px; border: 1px solid var(--hair-2, rgba(var(--ink), .16)); background: var(--surface, rgba(var(--ink), .05)); color: var(--text); padding: 0 34px 0 36px; font-family: var(--mono); font-size: 13px; outline: none; transition: border-color 150ms ease; }
.zl-lin-pick input::placeholder { color: var(--text-3); }
.zl-lin-pick input:focus { border-color: var(--accent, #babbf1); }
.zl-lin-pick input:focus-visible { border-color: var(--accent, #babbf1); outline: 2px solid var(--accent, #babbf1); outline-offset: 2px; box-shadow: 0 0 0 3px rgba(186, 187, 241, .22); }
.zl-lin-pick .zl-lin-clear { position: absolute; right: 8px; top: 50%; transform: translateY(-50%); border: 0; background: none; color: var(--text-3); cursor: pointer; font-size: 16px; line-height: 1; padding: 4px; }
.zl-lin-pick .zl-lin-clear[hidden] { display: none; }
.zl-lin-pick .zl-lin-clear:hover { color: var(--text); }
.zl-lin-seg { display: inline-flex; max-width: 100%; background: rgba(var(--ink), .06); border-radius: 9px; padding: 2px; gap: 2px; }
.zl-lin-seg button { border: 0; background: none; color: var(--text-2); font: inherit; font-size: 12px; padding: 5px 10px; border-radius: 7px; cursor: pointer; white-space: nowrap; }
.zl-lin-seg button.active { background: var(--accent, #babbf1); color: var(--on-text, #232634); font-weight: 600; }
.zl-lin-select { height: 34px; border-radius: 8px; border: 1px solid var(--hair-2, rgba(var(--ink), .14)); background: var(--surface, rgba(var(--ink), .05)); color: var(--text); font: inherit; font-size: 12px; padding: 0 10px; cursor: pointer; }
.zl-lin-select:focus-visible { border-color: var(--accent, #babbf1); outline: 2px solid var(--accent, #babbf1); outline-offset: 2px; }
.zl-lin-tag { display: inline-flex; align-items: center; font-size: 10.5px; font-weight: 600; letter-spacing: .03em; padding: 2px 7px; border-radius: 999px; white-space: nowrap; }
.zl-lin-trail { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-bottom: 12px; font-size: 12px; color: var(--text-3); }
.zl-lin-trail button { border: 0; background: rgba(var(--ink), .07); color: var(--text-2); border-radius: 6px; padding: 3px 8px; font-family: var(--mono); font-size: 11.5px; cursor: pointer; }
.zl-lin-trail button:hover { background: rgba(var(--ink), .14); color: var(--text); }
.zl-lin-hero { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; padding: 14px 16px; border-radius: 12px; background: var(--surface, rgba(var(--ink), .05)); border: 1px solid var(--hair, rgba(var(--ink), .1)); margin-bottom: 12px; }
.zl-lin-hero-title { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; min-width: 0; }
.zl-lin-hero-title h2 { margin: 0; font-family: var(--mono); font-size: 16px; overflow-wrap: anywhere; }
.zl-lin-stats { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.zl-lin-stat { font-size: 12px; padding: 4px 10px; border-radius: 8px; background: rgba(var(--ink), .06); color: var(--text-2); }
.zl-lin-stat b { color: var(--text); }
.zl-lin-cycle { font-size: 11.5px; padding: 4px 10px; border-radius: 8px; background: rgba(229, 200, 144, .18); color: #e5c890; }
.zl-lin-canvas-card { border-radius: 12px; border: 1px solid var(--hair, rgba(var(--ink), .1)); background: var(--surface, rgba(var(--ink), .04)); margin-bottom: 16px; overflow: hidden; }
.zl-lin-canvas-bar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px 12px; padding: 8px 14px; border-bottom: 1px solid var(--hair, rgba(var(--ink), .08)); font-size: 12px; color: var(--text-3); }
.zl-lin-canvas-hint { min-width: 0; flex: 1 1 260px; line-height: 1.45; }
.zl-lin-zoom { display: flex; align-items: center; gap: 4px; flex: 0 0 auto; white-space: nowrap; }
.zl-lin-zoom button { border: 1px solid rgba(var(--ink), .14); background: rgba(var(--ink), .04); color: var(--text-2); border-radius: 6px; padding: 2px 8px; font: inherit; font-size: 11.5px; cursor: pointer; }
.zl-lin-zoom button:hover { background: rgba(var(--ink), .1); color: var(--text); }
.zl-lin-zoom button.zl-lin-zpct { min-width: 48px; font-family: var(--mono); font-variant-numeric: tabular-nums; text-align: center; }
.zl-lin-scroll { overflow: auto; max-height: 560px; padding: 14px; }
.zl-lin-svg { display: block; margin: 0 auto; user-select: none; }
.zl-lin-node { cursor: pointer; }
.zl-lin-node rect.zl-lin-card { transition: stroke .15s, fill .15s; }
.zl-lin-node:hover rect.zl-lin-card { stroke: var(--accent, #babbf1); stroke-width: 2; }
.zl-lin-node:focus-visible { outline: 2px solid var(--accent, #babbf1); outline-offset: 2px; }
.zl-lin-node:focus-visible rect.zl-lin-card { stroke: var(--accent, #babbf1); stroke-width: 2.4; }
.zl-lin-edge-g { cursor: pointer; }
.zl-lin-edge-g:focus-visible { outline: 2px solid var(--accent, #babbf1); outline-offset: 2px; }
.zl-lin-edge-g path.wire { fill: none; stroke: rgba(140, 170, 238, .48); stroke-width: 1.8; transition: stroke .15s, stroke-width .15s; }
.zl-lin-edge-g.up path.wire { stroke: rgba(166, 209, 137, .55); }
.zl-lin-edge-g.down path.wire { stroke: rgba(140, 170, 238, .55); }
.zl-lin-edge-g.selected path.wire, .zl-lin-edge-g:hover path.wire, .zl-lin-edge-g.hovered path.wire, .zl-lin-edge-g:focus-visible path.wire { stroke: #ef9f76; stroke-width: 2.8; }
.zl-lin-edge-g rect.pill { fill: var(--bg, #303446); stroke: rgba(var(--ink), .18); stroke-width: 1; }
.zl-lin-edge-g.selected rect.pill, .zl-lin-edge-g:hover rect.pill, .zl-lin-edge-g.hovered rect.pill, .zl-lin-edge-g:focus-visible rect.pill { stroke: #ef9f76; stroke-width: 2; }
.zl-lin-proc rect.box { fill: rgba(239, 159, 118, .07); stroke: rgba(239, 159, 118, .45); stroke-width: 1.2; stroke-dasharray: 0; transition: stroke .15s, fill .15s; }
.zl-lin-edge-g:hover .zl-lin-proc rect.box, .zl-lin-edge-g.selected .zl-lin-proc rect.box, .zl-lin-edge-g:focus-visible .zl-lin-proc rect.box { fill: rgba(239, 159, 118, .16); stroke: #ef9f76; stroke-width: 2; }
.zl-lin-legend { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 4px 12px; margin-left: 2px; }
.zl-lin-legend i { display: inline-block; width: 14px; height: 10px; border-radius: 3px; vertical-align: -1px; margin-right: 5px; }
.zl-lin-canvas-card.full { position: fixed; inset: 0; z-index: 1000; margin: 0; border-radius: 0; display: flex; flex-direction: column; background: var(--bg, #303446); max-width: 100vw; box-sizing: border-box; }
.zl-lin-canvas-card.full .zl-lin-scroll { flex: 1 1 auto; max-height: none; }
.zl-lin-canvas-card.full .zl-lin-edge-detail { max-height: 38vh; overflow: auto; flex: 0 0 auto; max-width: 100%; box-sizing: border-box; }
#zl-lin-overlay button:focus-visible,
#zl-lin-overlay a:focus-visible,
#zl-lin-overlay [tabindex]:focus-visible { outline: 2px solid var(--accent, #babbf1); outline-offset: 2px; }
.zl-lin-scroll.panning { cursor: grabbing; }
.zl-lin-scroll { cursor: grab; }
.zl-lin-edge-detail { padding: 12px 16px; border-top: 1px solid var(--hair, rgba(var(--ink), .08)); background: rgba(var(--ink), .03); font-size: 12.5px; overflow-x: auto; max-width: 100%; box-sizing: border-box; }
.zl-lin-edge-detail h4 { margin: 0 0 8px; font-size: 12.5px; font-family: var(--mono); color: var(--text); display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; overflow-wrap: anywhere; }
.zl-lin-chips { display: flex; flex-direction: column; gap: 6px; margin-bottom: 12px; }
.zl-lin-chip-row { display: flex; flex-wrap: wrap; align-items: center; gap: 5px 6px; }
.zl-lin-chip-lbl { font-family: var(--mono); font-size: 11px; text-transform: uppercase; letter-spacing: .05em; color: var(--text-3); min-width: 92px; flex: 0 0 auto; }
.zl-lin-chip-row:not(.expanded) .zl-lin-chip-extra { display: none; }
.zl-lin-chip { border: 1px solid rgba(var(--ink), .12); background: rgba(var(--ink), .05); color: var(--text-2); border-radius: 7px; padding: 3px 8px; font-family: var(--mono); font-size: 11.5px; cursor: pointer; display: inline-flex; align-items: center; gap: 5px; }
.zl-lin-chip:hover { border-color: var(--accent, #babbf1); color: var(--text); }
.zl-lin-chip.inert { cursor: default; opacity: .82; }
.zl-lin-chip.inert:hover { border-color: rgba(var(--ink), .12); color: var(--text-2); }
.zl-lin-chip-toggle { border: 1px dashed rgba(var(--ink), .22); background: transparent; color: var(--accent, #babbf1); border-radius: 7px; padding: 3px 8px; font-family: var(--mono); font-size: 11px; font-weight: 600; cursor: pointer; }
.zl-lin-chip-toggle:hover { background: rgba(var(--ink), .07); border-color: var(--accent, #babbf1); }
.zl-lin-sec { margin-bottom: 20px; }
.zl-lin-sec h3 { margin: 0 0 8px; font-size: 13.5px; color: var(--text); display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.zl-lin-tbl-wrap { overflow-x: auto; -webkit-overflow-scrolling: touch; max-width: 100%; border-radius: 10px; border: 1px solid var(--hair, rgba(var(--ink), .1)); background: var(--surface, rgba(var(--ink), .03)); }
.zl-lin-tbl { width: 100%; min-width: 540px; border-collapse: collapse; font-size: 12.5px; }
.zl-lin-tbl th { text-align: left; font-family: var(--mono); font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: .06em; color: var(--text-3); padding: 10px 12px; border-bottom: 1px solid var(--hair, rgba(var(--ink), .1)); white-space: nowrap; }
.zl-lin-tbl td { padding: 9px 12px; border-bottom: 1px solid var(--hair, rgba(var(--ink), .06)); color: var(--text-2); vertical-align: top; }
.zl-lin-tbl tr:last-child td { border-bottom: 0; }
.zl-lin-tbl tr:hover td { background: rgba(var(--ink), .03); }
.zl-lin-link { border: 0; background: none; padding: 0; color: var(--accent, #babbf1); font-family: var(--mono); font-size: 12px; cursor: pointer; text-align: left; white-space: nowrap; }
.zl-lin-link:hover { text-decoration: underline; }
.zl-lin-hop { display: inline-block; min-width: 24px; text-align: center; font-family: var(--mono); font-size: 11px; padding: 1px 6px; border-radius: 6px; background: rgba(var(--ink), .08); color: var(--text-2); }
.zl-lin-ev { font-size: 11px; color: var(--text-3); margin-top: 2px; font-family: var(--mono); }
.zl-lin-note { color: var(--text-3); font-size: 12.5px; padding: 14px 2px; }
@media (max-width: 640px) {
  .zl-lin-controls { gap: 8px; }
  .zl-lin-pick { flex: 1 1 100%; }
  .zl-lin-pick input { font-size: 12px; padding-right: 28px; }
  .zl-lin-seg { flex: 1 1 auto; }
  .zl-lin-seg button { flex: 1 1 auto; padding: 5px 7px; font-size: 11.5px; text-align: center; }
  .zl-lin-hero { padding: 12px; gap: 10px; }
  .zl-lin-hero-title h2 { font-size: 14px; }
  .zl-lin-canvas-bar { padding: 8px 10px; }
  .zl-lin-zoom { flex-wrap: wrap; max-width: 100%; }
  .zl-lin-scroll { padding: 10px; max-height: 440px; }
  .zl-lin-chip-lbl { min-width: 0; margin-right: 4px; }
  .zl-lin-tbl th, .zl-lin-tbl td { padding: 8px 9px; }
  .zl-lin-edge-detail { padding: 10px 12px; }
  .zl-lin-canvas-card.full .zl-lin-edge-detail { max-height: 44vh; }
  .zl-lin-edge-detail .zl-lin-tbl { min-width: 0; width: 100%; display: block; }
  .zl-lin-edge-detail .zl-lin-tbl thead { display: none; }
  .zl-lin-edge-detail .zl-lin-tbl tbody { display: block; width: 100%; }
  .zl-lin-edge-detail .zl-lin-tbl tr { display: block; padding: 8px 10px; border-bottom: 1px solid var(--hair, rgba(var(--ink), .1)); }
  .zl-lin-edge-detail .zl-lin-tbl tr:last-child { border-bottom: 0; }
  .zl-lin-edge-detail .zl-lin-tbl td { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 8px; padding: 3px 0; border: 0; overflow-wrap: anywhere; }
  .zl-lin-edge-detail .zl-lin-tbl td::before { content: attr(data-label); font-family: var(--mono); font-size: 10px; font-weight: 600; text-transform: uppercase; letter-spacing: .05em; color: var(--text-3); flex: 0 0 auto; }
  .zl-lin-edge-detail .zl-lin-link { white-space: normal; overflow-wrap: anywhere; max-width: 100%; }
}
`;
  document.head.appendChild(style);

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

  // ---------- Paging ----------
  // a page of a table, and the most stores one column of the diagram draws
  const ROWS_PER_PAGE = 50;
  const MAX_PER_COLUMN = 30;
  // the most programs or jobs listed as chips above the diagram (and shown before "+N more")
  const MAX_CHIPS = 40;
  const PREVIEW_CHIPS = 8;
  // auto-fit moderately wide diagrams while keeping text readable
  const AUTO_FIT_MIN = 0.72;
  // the most stores the picker offers at once (the ones the text matches)
  const MAX_PICKER_OPTIONS = 100;

  // ---------- View state ----------
  const state = {
    browsePage: 1,
    browseKey: '',
    upPage: 1,
    downPage: 1,
    pageKey: '',
    selected: null, // store index or null (browse mode)
    query: '',
    kindFilter: 'all',
    direction: 'both', // 'both' | 'upstream' | 'downstream'
    maxDepth: 3,
    zoom: 1,
    userZoomed: false,
    chipsExpanded: { prog: false, job: false },
    full: false, // the diagram fills the window
    history: [], // previous store indices visited
    selectedPair: null, // "s->t" key for edge detail panel
    scrollEdgeDetail: false,
    pendingFocus: null,
  };

  function kindBadge(kind) {
    const m = kindMeta(kind);
    return `<span class="zl-lin-tag" style="background:${m.bg};color:${m.color}">${h(m.label)}</span>`;
  }

  function evidenceText(e) {
    const d = e.d || {};
    const parts = [];
    if (d.source_dd || d.target_dd) parts.push(`DD ${d.source_dd || '?'} → ${d.target_dd || '?'}`);
    if (d.source_fd || d.target_fd) parts.push(`FD ${d.source_fd || '?'} → ${d.target_fd || '?'}`);
    if (d.via_temp) parts.push(`via ${d.via_temp}${d.origin_step ? ` (from ${d.origin_step})` : ''}`);
    if (d.written_by) parts.push(d.written_by);
    if (d.source_cics_file) parts.push(`CICS ${d.source_cics_file}`);
    if (d.target_cics_file) parts.push(`CICS ${d.target_cics_file}`);
    if (d.transactions?.length) parts.push(`TRAN ${d.transactions.join(', ')}`);
    if (d.field_evidence) parts.push('field flow');
    return parts.join(' · ');
  }

  function pairLabel(list) {
    const first = list[0];
    const base = [first.p, first.j].filter(Boolean).join(' · ') || VIA_LABELS[first.v] || first.v;
    return list.length > 1 ? `${base} +${list.length - 1}` : base;
  }

  function trunc(text, maxLen) {
    return text.length > maxLen ? text.slice(0, maxLen - 1) + '…' : text;
  }

  function breakAtDots(text) {
    return h(text).replace(/\./g, '.<wbr>');
  }

  // ---------- SVG Layered Flow Diagram ----------
  // Stores are boxes in columns by hop. Between two columns sits a lane of
  // step boxes: one per program, job step and way (a forward relation goes
  // store -> step box -> store), so who moves the data has a box of its own
  // instead of a label on a wire. A relation back to the same or an earlier
  // column (a cycle) keeps an arched wire with a label.
  const NAME_LINE = 30; // characters of a store name on one line of its box

  // a dataset name broken at its dots into at most two lines
  function nameLines(name, perLine) {
    if (name.length <= perLine) return [name];
    let cut = name.lastIndexOf('.', perLine);
    if (cut < perLine / 2) cut = perLine - 1;
    const first = name.slice(0, cut + 1);
    return [first, trunc(name.slice(cut + 1), perLine)];
  }

  const STEP_TAG = {
    batch_program: 'PGM',
    jcl_utility: 'UTIL',
    program: 'ONLINE',
    cobol_sort: 'SORT',
    ddl_view: 'VIEW',
    idcams_aix: 'AIX',
  };
  // the files too: two job files may hold a job and step of one name
  function stepKey(e) {
    return [e.p || '', e.pf || '', e.j || '', e.jf || '', e.st || '', e.v || ''].join('|');
  }
  function stepTitle(e) {
    return e.p || VIA_LABELS[e.v] || e.v || '?';
  }
  function stepSub(e) {
    if (e.j) return `JOB ${e.j}${e.st ? ' · ' + e.st : ''}`;
    if (e.v === 'program') return 'online / CICS';
    return VIA_LABELS[e.v] || e.v || '';
  }

  function buildSvgDiagram(res) {
    const { centerIdx, up, down } = res;
    const cols = new Map(); // signedCol -> storeIdx[]
    const placed = new Set();
    const more = new Map(); // signedCol -> stores the diagram leaves out
    const place = (col, idx) => {
      // a store both up- and downstream (a cycle) is drawn once, where it
      // is first met, so no column is left empty
      // (a store left out of a full column may still be drawn in another)
      if (placed.has(idx)) return;
      if (!cols.has(col)) cols.set(col, []);
      // a long column is cut: the tables below page through every store
      if (cols.get(col).length >= MAX_PER_COLUMN) left.push([col, idx]);
      else {
        cols.get(col).push(idx);
        placed.add(idx);
      }
    };
    const left = [];
    for (const n of up.nodes) place(-n.depth, n.idx);
    place(0, centerIdx);
    for (const n of down.nodes) place(n.depth, n.idx);
    // a store drawn nowhere counts once, in the first column it was left out of
    const counted = new Set();
    for (const [col, idx] of left) {
      if (placed.has(idx) || counted.has(idx)) continue;
      counted.add(idx);
      more.set(col, (more.get(col) || 0) + 1);
    }

    const colKeys = [...cols.keys()].sort((a, b) => a - b);
    const NODE_W = 236;
    const NODE_H = 64;
    const STEP_W = 188;
    const STEP_H = 48;
    const WIRE = 46; // between a store box and a step box
    const ROW_GAP = 18;
    const STEP_GAP = 12;
    const PAD_X = 28;
    const PAD_Y = 34;
    const HEADER_Y = 20;
    const BACK_LANE_H = 26;
    const PITCH = NODE_W + WIRE + STEP_W + WIRE;

    // column grid coordinates first (y depends on how many back-edge lanes sit above row 0)
    const colOf = new Map(); // storeIdx -> { col, ci, ri }
    const colX = new Map();
    colKeys.forEach((col, ci) => {
      colX.set(col, PAD_X + ci * PITCH);
      cols.get(col).forEach((idx, ri) => {
        colOf.set(idx, { col, ci, ri });
      });
    });

    // forward relations become step boxes in the lane before the target's
    // column; backward ones (cycles) are grouped by store pair and routed
    // through dedicated top lanes clear of the column headers
    const steps = new Map(); // key -> { lane, key, first, list, ins:Set, outs:Set, side }
    const backs = new Map(); // "s->t" -> { s, t, side, list }
    const addAll = (items, side) => {
      for (const { edge } of items) {
        const a = colOf.get(edge.s);
        const b = colOf.get(edge.t);
        if (!a || !b) continue;
        if (a.ci >= b.ci) {
          const key = `${edge.s}->${edge.t}`;
          if (!backs.has(key)) backs.set(key, { s: edge.s, t: edge.t, side, list: [] });
          const g = backs.get(key);
          if (!g.list.includes(edge)) g.list.push(edge);
          continue;
        }
        const key = `${b.ci}|${stepKey(edge)}`;
        if (!steps.has(key)) steps.set(key, { lane: b.ci, key, first: edge, list: [], ins: new Set(), outs: new Set(), side });
        const st = steps.get(key);
        if (!st.list.includes(edge)) st.list.push(edge);
        st.ins.add(edge.s);
        st.outs.add(edge.t);
      }
    };
    addAll(up.edges, 'up');
    addAll(down.edges, 'down');

    // pack back-edges into non-overlapping horizontal lanes above row 0
    const backOutOf = new Map();
    const backInOf = new Map();
    for (const g of backs.values()) {
      if (!backOutOf.has(g.s)) backOutOf.set(g.s, []);
      backOutOf.get(g.s).push(g);
      if (!backInOf.has(g.t)) backInOf.set(g.t, []);
      backInOf.get(g.t).push(g);
    }
    const anchorX = (nodeIdx, g, isOut) => {
      const base = colX.get(colOf.get(nodeIdx).col) + NODE_W / 2;
      const sameCol = colOf.get(g.s).ci === colOf.get(g.t).ci;
      const outs = backOutOf.get(nodeIdx) || [];
      const ins = backInOf.get(nodeIdx) || [];
      const list = isOut ? outs : ins;
      const i = list.indexOf(g);
      const hasBoth = outs.length > 0 && ins.length > 0;
      const shift = (sameCol || hasBoth) ? (isOut ? 22 : -22) : 0;
      const step = list.length > 1 ? Math.min(16, 64 / (list.length - 1)) : 0;
      const spread = (i - (list.length - 1) / 2) * step;
      return Math.round(base + shift + spread);
    };
    const backItems = [...backs.entries()].map(([key, g]) => {
      const x1 = anchorX(g.s, g, true);
      const x2 = anchorX(g.t, g, false);
      const lbl = trunc(pairLabel(g.list), 22);
      const pillW = Math.max(54, lbl.length * 6.5 + 14);
      const lx = (x1 + x2) / 2;
      const lo = Math.min(x1, x2, lx - pillW / 2) - 10;
      const hi = Math.max(x1, x2, lx + pillW / 2) + 10;
      return { key, g, x1, x2, lbl, pillW, lx, lo, hi, span: Math.abs(x1 - x2) };
    });
    // shortest arches sit in lower (inner) lanes so longer arches span cleanly over them
    backItems.sort((a, b) => a.span - b.span || a.lo - b.lo);
    const backLaneSpans = [];
    for (const item of backItems) {
      let laneIdx = -1;
      for (let l = 0; l < backLaneSpans.length; l += 1) {
        if (backLaneSpans[l].every(([lo, hi]) => item.hi <= lo || item.lo >= hi)) {
          laneIdx = l;
          backLaneSpans[l].push([item.lo, item.hi]);
          break;
        }
      }
      if (laneIdx < 0) {
        laneIdx = backLaneSpans.length;
        backLaneSpans.push([[item.lo, item.hi]]);
      }
      item.innerLane = laneIdx;
    }
    const backLaneCount = backLaneSpans.length;
    // keep column headers (y=20) strictly above the topmost cycle pill (y>=42.5)
    // and keep row 0 cards strictly below the lowest cycle pill
    const TOP = backLaneCount ? (36 + backLaneCount * BACK_LANE_H + 14) : (PAD_Y + 18);

    // stores: top-aligned columns, so a short column is seen without scrolling
    const pos = new Map();
    colKeys.forEach((col, ci) => {
      const x = colX.get(col);
      cols.get(col).forEach((idx, ri) => {
        pos.set(idx, { x, y: TOP + ri * (NODE_H + ROW_GAP), col, ci });
      });
    });

    // each lane: steps in the order of the stores they join, kept apart
    const lanes = new Map();
    for (const st of steps.values()) {
      if (!lanes.has(st.lane)) lanes.set(st.lane, []);
      const ys = [...st.ins, ...st.outs].map((i) => pos.get(i).y + NODE_H / 2);
      st.want = ys.reduce((a, b) => a + b, 0) / ys.length - STEP_H / 2;
      lanes.get(st.lane).push(st);
    }
    const shown = new Map(); // key -> step placed in the diagram
    const laneMore = new Map(); // lane -> steps left out
    let bottom = TOP;
    for (const [lane, list] of lanes) {
      list.sort((a, b) => a.want - b.want || stepTitle(a.first).localeCompare(stepTitle(b.first)));
      if (list.length > MAX_PER_COLUMN) laneMore.set(lane, list.length - MAX_PER_COLUMN);
      let y = TOP;
      const x = PAD_X + (lane - 1) * PITCH + NODE_W + WIRE;
      for (const st of list.slice(0, MAX_PER_COLUMN)) {
        y = Math.max(y, st.want);
        st.x = x;
        st.y = y;
        shown.set(st.key, st);
        y += STEP_H + STEP_GAP;
      }
      bottom = Math.max(bottom, y);
    }
    const maxRows = Math.max(1, ...colKeys.map((k) => cols.get(k).length + (more.has(k) ? 1 : 0)));
    const totalW = PAD_X * 2 + colKeys.length * NODE_W + Math.max(0, colKeys.length - 1) * (PITCH - NODE_W);
    const totalH = Math.max(TOP + maxRows * (NODE_H + ROW_GAP), bottom + (laneMore.size ? 24 : 0)) + PAD_Y;

    const sel = state.selectedPair;
    const wire = (x1, y1, x2, y2) => {
      const dx = Math.max(24, (x2 - x1) * 0.5);
      return `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
    };

    // Column headers (dedicated top strip, always clear of cycle lanes below)
    const headersSvg = colKeys.map((col) => {
      const x = colX.get(col) + NODE_W / 2;
      const label = col === 0 ? 'SELECTED STORE' : (col < 0 ? `UPSTREAM (${Math.abs(col)} hop${Math.abs(col) > 1 ? 's' : ''})` : `DOWNSTREAM (${col} hop${col > 1 ? 's' : ''})`);
      return `<text x="${x}" y="${HEADER_Y}" text-anchor="middle" fill="var(--text-3, #a5adce)" font-size="10" font-weight="600" letter-spacing="0.06em">${h(label)}</text>`;
    }).join('');
    const laneHeadersSvg = [...lanes.keys()].map((lane) => {
      const x = PAD_X + (lane - 1) * PITCH + NODE_W + WIRE + STEP_W / 2;
      return `<text x="${x}" y="${HEADER_Y}" text-anchor="middle" fill="var(--text-3, #a5adce)" font-size="10" font-weight="600" letter-spacing="0.06em">PROGRAM · JOB STEP</text>`;
    }).join('');
    const moreSvg = colKeys.filter((col) => more.has(col)).map((col) => {
      const list = cols.get(col);
      const last = pos.get(list[list.length - 1]);
      const n = more.get(col);
      return `<text x="${last.x + NODE_W / 2}" y="${last.y + NODE_H + ROW_GAP + 14}" text-anchor="middle" fill="var(--text-3, #a5adce)" font-size="11">+${n.toLocaleString()} more ${n === 1 ? 'store' : 'stores'}: see the table below</text>`;
    }).join('') + [...laneMore.entries()].map(([lane, n]) => {
      const x = PAD_X + (lane - 1) * PITCH + NODE_W + WIRE + STEP_W / 2;
      const laneSteps = lanes.get(lane).slice(0, MAX_PER_COLUMN);
      const y = laneSteps[laneSteps.length - 1].y + STEP_H + 18;
      return `<text x="${x}" y="${y}" text-anchor="middle" fill="var(--text-3, #a5adce)" font-size="11">+${n.toLocaleString()} more ${n === 1 ? 'step' : 'steps'}: see the table below</text>`;
    }).join('');

    // wires through the step boxes
    const stepWires = [...shown.values()].map((st) => {
      const isSel = sel === st.key;
      const cls = `zl-lin-edge-g ${st.side}${isSel ? ' selected' : ''}`;
      const midY = st.y + STEP_H / 2;
      const e = st.first;
      const stepAria = `${stepTitle(e)}${e.j ? ` in job ${e.j}${e.st ? ' step ' + e.st : ''}` : ''}, ${st.list.length} ${st.list.length === 1 ? 'link' : 'links'}, show evidence`;
      const ins = [...st.ins].map((i) => {
        const a = pos.get(i);
        return `<path class="wire" d="${wire(a.x + NODE_W, a.y + NODE_H / 2, st.x, midY)}"/>`;
      }).join('');
      const outs = [...st.outs].map((i) => {
        const b = pos.get(i);
        return `<path class="wire" d="${wire(st.x + STEP_W, midY, b.x - 4, b.y + NODE_H / 2)}" marker-end="url(#zl-lin-arrow${isSel ? '-sel' : ''})"/>`;
      }).join('');
      return `<g class="${cls}" data-edge-pair="${hk(st.key)}" tabindex="0" role="button" aria-label="${hk(stepAria)}" aria-expanded="${isSel ? 'true' : 'false'}">${ins}${outs}${stepBox(st)}</g>`;
    }).join('');

    // step boxes: the program (or utility) and its job step
    function stepBox(st) {
      const e = st.first;
      const tag = STEP_TAG[e.v] || 'STEP';
      const tagW = Math.max(30, tag.length * 6.6 + 10);
      const tip = st.list.map((x) => `${stores[x.s].name} → ${stores[x.t].name}`).join('\n');
      const extra = st.list.length > 1 ? ` · ${st.list.length} links` : '';
      return `<g class="zl-lin-proc" transform="translate(${st.x},${st.y})">
        <title>${h(stepTitle(e))}${e.j ? ` in job ${h(e.j)}${e.st ? ' step ' + h(e.st) : ''}` : ''} (${h(VIA_LABELS[e.v] || e.v)})\nThe wires show the files this step reads and writes; the pairs it links:\n${h(tip)}\nClick for the evidence</title>
        <rect class="box" width="${STEP_W}" height="${STEP_H}" rx="6"/>
        <rect x="8" y="8" width="${tagW}" height="14" rx="4" fill="rgba(239, 159, 118, .18)"/>
        <text x="${8 + tagW / 2}" y="18.5" text-anchor="middle" fill="#ef9f76" font-size="8.5" font-weight="700" letter-spacing="0.04em">${h(tag)}</text>
        <text x="${14 + tagW}" y="19" fill="var(--text, #c6d0f5)" font-family="var(--mono)" font-size="12" font-weight="700">${h(trunc(stepTitle(e), Math.floor((STEP_W - tagW - 22) / 7.2)))}</text>
        <text x="8" y="38" fill="var(--text-3, #a5adce)" font-family="var(--mono)" font-size="10.5">${h(trunc(stepSub(e) + extra, 27))}</text>
      </g>`;
    }

    // backward (cycle) relations: rounded arches in dedicated top lanes below column headers.
    // Rendered in two passes (all wires in a lower <g>, then all pills above) so higher-lane
    // vertical wires never slice across lower-lane pill labels.
    const backMeta = backItems.map((item) => {
      const { key, g, x1, x2, lbl, pillW, lx, innerLane } = item;
      const a = pos.get(g.s);
      const b = pos.get(g.t);
      const y1 = a.y;
      const y2 = b.y;
      const apexY = TOP - 24 - innerLane * BACK_LANE_H;
      const dir = x2 < x1 ? -1 : 1;
      const r = Math.min(18, Math.abs(x1 - x2) / 2, Math.max(6, (Math.min(y1, y2) - apexY) / 2));
      const d = `M ${x1} ${y1} L ${x1} ${apexY + r} Q ${x1} ${apexY} ${x1 + dir * r} ${apexY} L ${x2 - dir * r} ${apexY} Q ${x2} ${apexY} ${x2} ${apexY + r} L ${x2} ${y2 - 3}`;
      const isSel = sel === key;
      const tip = g.list.map((e) => `${stores[e.s].name} → ${stores[e.t].name} via ${e.p || e.v}${e.j ? ` (${e.j}${e.st ? '.' + e.st : ''})` : ''}`).join('\n');
      const aria = `Cycle ${stores[g.s].name} to ${stores[g.t].name} via ${pairLabel(g.list)}, show evidence`;
      return { key, g, lbl, pillW, lx, apexY, d, isSel, tip, aria };
    });
    const backWiresSvg = backMeta.length
      ? `<g class="zl-lin-back-wires">${backMeta.map(({ key, g, d, isSel, tip }) => `<g class="zl-lin-edge-g back ${g.side}${isSel ? ' selected' : ''}" data-edge-pair="${hk(key)}">
        <title>${h(tip)}</title>
        <path class="wire" d="${d}" marker-end="url(#zl-lin-arrow${isSel ? '-sel' : ''})"/>
      </g>`).join('')}</g>`
      : '';
    const backPillsSvg = backMeta.length
      ? `<g class="zl-lin-back-pills">${backMeta.map(({ key, g, lbl, pillW, lx, apexY, isSel, tip, aria }) => `<g class="zl-lin-edge-g back ${g.side}${isSel ? ' selected' : ''}" data-edge-pair="${hk(key)}" tabindex="0" role="button" aria-label="${hk(aria)}" aria-expanded="${isSel ? 'true' : 'false'}">
        <title>${h(tip)}</title>
        <rect class="pill" x="${lx - pillW / 2}" y="${apexY - 9.5}" width="${pillW}" height="19" rx="9"/>
        <text x="${lx}" y="${apexY + 3.5}" text-anchor="middle" fill="var(--text-2, #b5bfe2)" font-family="var(--mono)" font-size="10">${h(lbl)}</text>
      </g>`).join('')}</g>`
      : '';

    // store boxes: kind, the whole name on up to two lines, counts
    const nodesSvg = [...pos.entries()].map(([idx, p]) => {
      const s = stores[idx];
      const m = kindMeta(s.kind);
      const isCenter = idx === centerIdx;
      const stroke = isCenter ? m.color : 'rgba(198,208,245,0.22)';
      const strokeW = isCenter ? 2.4 : 1.1;
      const fill = isCenter ? 'var(--bg, #303446)' : 'var(--surface, #292c3c)';
      const sub = s.dbd ? `DBD ${s.dbd}` : (s.cics_files?.length ? `CICS ${s.cics_files[0]}` : `${s.in || 0} in · ${s.out || 0} out`);
      const tagW = Math.max(32, m.short.length * 7 + 12);
      const lines = nameLines(s.name, NAME_LINE);
      const nameSvg = lines.map((ln, i) => `<text x="14" y="${lines.length === 1 ? 46 : 40 + i * 15}" fill="var(--text, #c6d0f5)" font-family="var(--mono)" font-size="11.5" font-weight="${isCenter ? '700' : '500'}">${h(ln)}</text>`).join('');
      const nodeAria = isCenter
        ? `${s.name} (${m.label}), selected store`
        : `${s.name} (${m.label}), center lineage here`;
      return `<g class="zl-lin-node" data-node-idx="${idx}" tabindex="0" role="button" aria-label="${hk(nodeAria)}" transform="translate(${p.x},${p.y})">
        <title>${h(s.name)} (${h(m.label)})${isCenter ? ' — selected store' : ' — click to center lineage here'}</title>
        <rect class="zl-lin-card" width="${NODE_W}" height="${NODE_H}" rx="10" fill="${fill}" stroke="${stroke}" stroke-width="${strokeW}"/>
        <rect x="0" y="0" width="5" height="${NODE_H}" rx="2.5" fill="${m.color}"/>
        <rect x="14" y="8" width="${tagW}" height="16" rx="8" fill="${m.bg}"/>
        <text x="${14 + tagW / 2}" y="19.5" text-anchor="middle" fill="${m.color}" font-size="9.5" font-weight="700">${h(m.short)}</text>
        <text x="${NODE_W - 10}" y="19.5" text-anchor="end" fill="var(--text-3, #a5adce)" font-size="10">${h(trunc(sub, 22))}</text>
        ${nameSvg}
      </g>`;
    }).join('');

    const w = Math.round(totalW * state.zoom);
    const ht = Math.round(totalH * state.zoom);
    const centerP = pos.get(centerIdx);
    // the detail panel reads a step box's relations like a store pair's
    const grouped = new Map([...backs]);
    for (const st of steps.values()) {
      const first = st.list[0];
      grouped.set(st.key, { s: first.s, t: first.t, list: st.list, step: st });
    }
    return {
      grouped,
      width: totalW,
      height: totalH,
      centerPos: centerP ? { x: centerP.x, y: centerP.y, w: NODE_W, h: NODE_H } : null,
      hidden: [...more.values()].reduce((a, b) => a + b, 0),
      svg: `<svg class="zl-lin-svg" width="${w}" height="${ht}" viewBox="0 0 ${totalW} ${totalH}" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <marker id="zl-lin-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M 0 1 L 10 5 L 0 9 z" fill="rgba(140, 170, 238, .75)"/>
          </marker>
          <marker id="zl-lin-arrow-sel" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M 0 1 L 10 5 L 0 9 z" fill="#ef9f76"/>
          </marker>
        </defs>
        ${headersSvg}
        ${laneHeadersSvg}
        ${backWiresSvg}
        ${backPillsSvg}
        ${stepWires}
        ${nodesSvg}
        ${moreSvg}
      </svg>`,
    };
  }

  function renderEdgeTable(title, items, emptyText, api, pagerId, page) {
    if (!items.length) {
      return `<section class="zl-lin-sec"><h3>${h(title)} <span class="zl-cell-muted" style="font-weight:400">(0)</span></h3><div class="zl-lin-note">${h(emptyText)}</div></section>`;
    }
    const sorted = items.slice().sort((a, b) =>
      a.hop - b.hop
      || stores[a.edge.s].name.localeCompare(stores[b.edge.s].name)
      || stores[a.edge.t].name.localeCompare(stores[b.edge.t].name)
    );
    const pg = api.pageOf(sorted.length, page, ROWS_PER_PAGE);
    const rows = sorted.slice(pg.start, pg.end).map(({ edge: e, hop }) => {
      const src = stores[e.s];
      const dst = stores[e.t];
      const progCell = e.p
        ? (e.pf && SC.exists(e.pf)
          ? `<button type="button" class="zl-lin-link" data-open-ref="${hk(e.pf)}" title="Open ${hk(e.p)} on map">${h(e.p)}</button>`
          : `<span class="zl-mono">${h(e.p)}</span>`)
        : '<span class="zl-cell-muted">—</span>';
      const jobText = e.j ? `${e.j}${e.st ? '.' + e.st : ''}` : '';
      const jobCell = jobText
        ? (e.jf && SC.exists(e.jf)
          ? `<button type="button" class="zl-lin-link" data-open-ref="${hk(e.jf)}" title="Open job ${hk(e.j)} on map">${h(jobText)}</button>`
          : `<span class="zl-mono">${h(jobText)}</span>`)
        : '<span class="zl-cell-muted">—</span>';
      const ev = evidenceText(e);
      return `<tr>
        <td><span class="zl-lin-hop">${hop}</span></td>
        <td><div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">${kindBadge(src.kind)}<button type="button" class="zl-lin-link" data-center-idx="${e.s}" title="Center lineage on ${hk(src.name)}">${h(src.name)}</button></div></td>
        <td><div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">${kindBadge(dst.kind)}<button type="button" class="zl-lin-link" data-center-idx="${e.t}" title="Center lineage on ${hk(dst.name)}">${h(dst.name)}</button></div></td>
        <td>${progCell}</td>
        <td>${jobCell}</td>
        <td><div>${h(VIA_LABELS[e.v] || e.v)}</div>${ev ? `<div class="zl-lin-ev">${h(ev)}</div>` : ''}</td>
      </tr>`;
    }).join('');
    return `<section class="zl-lin-sec">
      <h3>${h(title)} <span class="zl-cell-muted" style="font-weight:400">(${items.length})</span></h3>
      <div class="zl-lin-tbl-wrap">
        <table class="zl-lin-tbl">
          <thead><tr><th>Hop</th><th>Source</th><th>Target</th><th>Program</th><th>Job / Step</th><th>How / Evidence</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
      ${api.pagerHtml(pagerId, pg, sorted.length, 'relations')}
    </section>`;
  }

  function selectStore(idx, pushHistory = true) {
    if (pushHistory && state.selected !== null && state.selected !== idx) {
      state.history.push(state.selected);
      if (state.history.length > 12) state.history.shift();
    }
    state.selected = idx;
    state.selectedPair = null;
    state.query = idx !== null ? pickerValue(idx) : '';
    state.zoom = 1;
    state.userZoomed = false;
    state.chipsExpanded = { prog: false, job: false };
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

  // ---------- Main Renderer ----------
  function renderLineage(main, api) {
    // the store list has no diagram: full screen ends; and whatever drew
    // this, a layer no longer wanted comes down here, not in the renderer
    // of one mode (CodeRabbit on PR 196)
    if (state.selected === null) state.full = false;
    if (!state.full) document.getElementById('zl-lin-overlay')?.remove();
    const counts = {
      all: stores.length,
      dataset: stores.filter((s) => kindMeta(s.kind).group === 'dataset').length,
      vsam: stores.filter((s) => kindMeta(s.kind).group === 'vsam').length,
      db2: stores.filter((s) => kindMeta(s.kind).group === 'db2').length,
      ims: stores.filter((s) => kindMeta(s.kind).group === 'ims').length,
      cics: stores.filter((s) => kindMeta(s.kind).group === 'cics').length,
    };

    const filterPills = [
      ['all', `All (${counts.all})`],
      ['dataset', `Datasets (${counts.dataset})`],
      ['vsam', `VSAM (${counts.vsam})`],
      ['db2', `DB2 (${counts.db2})`],
      ['ims', `IMS (${counts.ims})`],
      ...(counts.cics ? [['cics', `CICS (${counts.cics})`]] : []),
    ].map(([k, lbl]) => `<button type="button" class="zl-filter-pill ${state.kindFilter === k ? 'active' : ''}" data-lin-kind="${k}" aria-pressed="${state.kindFilter === k ? 'true' : 'false'}">${h(lbl)}</button>`).join('');

    const datalistOpts = pickerOptions(state.selected === null ? state.query : '');

    // the diagram's scroll, read before the page is drawn again
    const scrolled = main.querySelector('.zl-lin-scroll');
    if (scrolled && !state.full) state.savedScroll = { key: state.scrollKey, at: [scrolled.scrollLeft, scrolled.scrollTop] };
    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Data Lineage</h1>
            <p>Trace upstream inputs and downstream outputs across datasets, VSAMs, DB2 tables and IMS databases, with mediating programs and jobs</p>
          </div>
          ${state.selected !== null ? `<button type="button" class="zl-back-btn" id="zl-lin-browse">← All stores (${stores.length})</button>` : ''}
        </header>
        <div class="zl-lin-controls">
          <div class="zl-lin-pick">
            <svg class="zl-lin-pick-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>
            <input id="zl-lin-input" type="text" list="zl-lin-datalist" placeholder="Search dataset, VSAM, DB2, IMS…" value="${hk(state.query)}" autocomplete="off" aria-label="Choose or search a data store">
            <datalist id="zl-lin-datalist">${datalistOpts}</datalist>
            <button type="button" class="zl-lin-clear" id="zl-lin-clear" title="Clear" aria-label="Clear"${state.query ? '' : ' hidden'}>×</button>
          </div>
          <div class="zl-lin-seg" role="group" aria-label="Direction">
            <button type="button" class="${state.direction === 'both' ? 'active' : ''}" data-lin-dir="both" aria-pressed="${state.direction === 'both' ? 'true' : 'false'}">Both</button>
            <button type="button" class="${state.direction === 'upstream' ? 'active' : ''}" data-lin-dir="upstream" aria-pressed="${state.direction === 'upstream' ? 'true' : 'false'}">Predecessors</button>
            <button type="button" class="${state.direction === 'downstream' ? 'active' : ''}" data-lin-dir="downstream" aria-pressed="${state.direction === 'downstream' ? 'true' : 'false'}">Successors</button>
          </div>
          <select id="zl-lin-depth" class="zl-lin-select" aria-label="Maximum hops">
            <option value="1" ${state.maxDepth === 1 ? 'selected' : ''}>1 hop</option>
            <option value="2" ${state.maxDepth === 2 ? 'selected' : ''}>2 hops</option>
            <option value="3" ${state.maxDepth === 3 ? 'selected' : ''}>3 hops</option>
            <option value="all" ${state.maxDepth === Infinity ? 'selected' : ''}>All hops</option>
          </select>
        </div>
        ${state.selected === null ? `<div class="zl-filter-bar">${filterPills}</div>` : ''}
        <div id="zl-lin-body"></div>
      </div>`;

    const body = main.querySelector('#zl-lin-body');
    const input = main.querySelector('#zl-lin-input');
    const clearBtn = main.querySelector('#zl-lin-clear');
    const syncClear = () => { if (clearBtn) clearBtn.hidden = !input.value; };
    syncClear();

    function redraw() {
      renderLineage(main, api);
    }

    if (state.selected === null) {
      renderBrowse(body, api, redraw);
    } else {
      renderFocused(body, api, redraw);
    }

    // Bind top controls
    main.querySelector('#zl-lin-browse')?.addEventListener('click', () => {
      state.selected = null;
      state.selectedPair = null;
      state.history = [];
      state.query = '';
      redraw();
    });
    clearBtn?.addEventListener('click', () => {
      state.selected = null;
      state.selectedPair = null;
      state.history = [];
      state.query = '';
      redraw();
      main.querySelector('#zl-lin-input')?.focus();
    });
    // Typing only filters: a name that matches while the user is still
    // typing (APP.DATA on the way to APP.DATA.HISTORY) is not opened, as the
    // redraw would take the focus. A datalist pick, Enter or leaving the
    // field (change) opens it.
    const commit = () => {
      const exact = findStoreIndexByPick(input.value);
      if (exact !== null && state.selected !== exact) {
        selectStore(exact);
        redraw();
      }
    };
    const refreshFilter = () => {
      // the view was drawn again (cleared, a store picked, another view)
      if (!input.isConnected) return;
      const list = main.querySelector('#zl-lin-datalist');
      if (list) list.innerHTML = pickerOptions(input.value);
      if (state.selected === null) renderBrowse(body, api, redraw);
    };
    // typing waits for a pause before it filters the list and the picker
    let typing = null;
    input.addEventListener('input', (ev) => {
      state.query = input.value;
      syncClear();
      clearTimeout(typing);
      if (ev.inputType === 'insertReplacementText' || ev.inputType === undefined) {
        const trimmed = input.value.trim();
        const exact = trimmed ? findStoreIndexByPick(trimmed) : null;
        if (exact !== null) {
          if (state.selected !== exact) {
            selectStore(exact);
            redraw();
          }
          return;
        }
        // Empty (e.g. Escape clear) or unmatched programmatic input: refresh list & browse table
        refreshFilter();
        return;
      }
      typing = setTimeout(refreshFilter, 150);
    });
    input.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') commit(); });
    input.addEventListener('change', commit);
    main.querySelectorAll('[data-lin-kind]').forEach((b) => {
      b.addEventListener('click', () => {
        state.kindFilter = b.dataset.linKind;
        redraw();
      });
    });
    main.querySelectorAll('[data-lin-dir]').forEach((b) => {
      b.addEventListener('click', () => {
        state.direction = b.dataset.linDir;
        state.zoom = 1;
        state.userZoomed = false;
        redraw();
      });
    });
    main.querySelector('#zl-lin-depth').addEventListener('change', (ev) => {
      // "All hops" has no limit: the visited stores end the walk
      state.maxDepth = ev.target.value === 'all' ? Infinity : Math.max(1, parseInt(ev.target.value, 10) || 3);
      state.zoom = 1;
      state.userZoomed = false;
      redraw();
    });
  }

  function renderBrowse(body, api, redraw) {
    if (!stores.length) {
      body.innerHTML = `<div class="zl-empty">No datasets, VSAM files, DB2 tables or IMS segments were found in this scan.</div>`;
      return;
    }
    const q = state.query.trim().toLowerCase();
    const list = stores
      .map((s, idx) => ({ s, idx }))
      .filter(({ s }) => (state.kindFilter === 'all' || kindMeta(s.kind).group === state.kindFilter)
        && (!q || s.name.toLowerCase().includes(q) || (s.dbd && s.dbd.toLowerCase().includes(q))))
      .sort((a, b) => (((b.s.in || 0) + (b.s.out || 0)) - ((a.s.in || 0) + (a.s.out || 0))) || a.s.name.localeCompare(b.s.name));

    if (!list.length) {
      body.innerHTML = `<div class="zl-empty">No stores match your filter.</div>`;
      return;
    }
    const browseKey = `${q}|${state.kindFilter}`;
    if (state.browseKey !== browseKey) {
      state.browseKey = browseKey;
      state.browsePage = 1;
    }
    const pg = api.pageOf(list.length, state.browsePage, ROWS_PER_PAGE);
    state.browsePage = pg.page;
    const shown = list.slice(pg.start, pg.end);
    body.innerHTML = `
      <div class="zl-lin-note">Select any store below to trace its upstream predecessors, downstream successors, and mediating programs &amp; jobs. ${list.length.toLocaleString()} stores (${edges.length.toLocaleString()} dataflow relations total).</div>
      <div class="zl-lin-tbl-wrap">
        <table class="zl-lin-tbl">
          <thead><tr><th>Store</th><th>Type</th><th>Predecessors</th><th>Successors</th><th>Details</th></tr></thead>
          <tbody>
            ${shown.map(({ s, idx }) => `
              <tr style="cursor:pointer" data-pick-store="${idx}">
                <td><button type="button" class="zl-lin-link" data-pick-store="${idx}">${h(s.name)}</button></td>
                <td>${kindBadge(s.kind)}</td>
                <td class="zl-mono">${s.in || 0}</td>
                <td class="zl-mono">${s.out || 0}</td>
                <td class="zl-mono zl-cell-muted">${h([s.dbd ? 'DBD ' + s.dbd : '', s.cics_files?.length ? 'CICS ' + s.cics_files.join(', ') : ''].filter(Boolean).join(' · ') || '—')}</td>
              </tr>`).join('')}
          </tbody>
        </table>
      </div>
      ${api.pagerHtml('zl-lin-browse-pager', pg, list.length, 'stores')}`;
    api.bindPager(body, 'zl-lin-browse-pager', (n) => {
      state.browsePage = n;
      renderBrowse(body, api, redraw);
      body.scrollIntoView({ block: 'start' });
    });
    body.querySelectorAll('[data-pick-store]').forEach((el) => {
      el.addEventListener('click', (ev) => {
        ev.stopPropagation();
        selectStore(+el.dataset.pickStore);
        redraw();
      });
    });
  }

  // the last walk, kept while the store, direction and hops stay the same
  // (moving between pages of its tables walks nothing again)
  let walked = { key: '', res: null };
  function renderFocused(body, api, redraw) {
    const center = stores[state.selected];
    const viewKey = `${state.selected}|${state.direction}|${state.maxDepth}`;
    if (walked.key !== viewKey) walked = { key: viewKey, res: computeLineage(state.selected, state.direction, state.maxDepth) };
    if (state.pageKey !== viewKey) {
      state.pageKey = viewKey;
      state.upPage = 1;
      state.downPage = 1;
    }
    const res = walked.res;
    const { grouped, svg, hidden, width, height, centerPos } = buildSvgDiagram(res);
    const allEdges = [...res.up.edges, ...res.down.edges].map((x) => x.edge);

    // Distinct mediating programs and jobs
    const progMap = new Map();
    const jobMap = new Map();
    for (const e of allEdges) {
      if (e.p && !progMap.has(e.p)) progMap.set(e.p, e.pf || '');
      if (e.j && !jobMap.has(e.j)) jobMap.set(e.j, e.jf || '');
    }

    const trailHtml = state.history.length
      ? `<div class="zl-lin-trail"><span>Path:</span>${state.history.map((idx, i) => `<button type="button" data-trail-i="${i}">${h(stores[idx].name)}</button><span>→</span>`).join('')}<span class="zl-mono" style="color:var(--text)">${h(center.name)}</span></div>`
      : '';

    const edgeDetailHtml = (() => {
      if (!state.selectedPair || !grouped.has(state.selectedPair)) return '';
      const g = grouped.get(state.selectedPair);
      const src = stores[g.s];
      const dst = stores[g.t];
      const n = `${g.list.length} ${g.list.length === 1 ? 'link' : 'links'}`;
      // a step box: what the program and job step read and write
      const title = g.step
        ? `${stepTitle(g.step.first)}${g.step.first.j ? ` in ${g.step.first.j}${g.step.first.st ? '.' + g.step.first.st : ''}` : ''}: ${g.step.ins.size} in, ${g.step.outs.size} out (${n})`
        : `${src.name} → ${dst.name} (${n})`;
      const fromTo = (e) => g.step
        ? `<td data-label="From → To"><button type="button" class="zl-lin-link" data-center-idx="${e.s}">${breakAtDots(stores[e.s].name)}</button> → <button type="button" class="zl-lin-link" data-center-idx="${e.t}">${breakAtDots(stores[e.t].name)}</button></td>`
        : '';
      return `<div class="zl-lin-edge-detail">
        <h4><span>${breakAtDots(title)}</span><button type="button" class="zl-lin-link" id="zl-lin-edge-close">Close</button></h4>
        <div class="zl-lin-tbl-wrap"><table class="zl-lin-tbl">
          <thead><tr>${g.step ? '<th>From → To</th>' : ''}<th>Program</th><th>Job / Step</th><th>Via</th><th>Evidence</th></tr></thead>
          <tbody>${g.list.map((e) => `<tr>${fromTo(e)}
            <td data-label="Program">${e.pf && SC.exists(e.pf) ? `<button type="button" class="zl-lin-link" data-open-ref="${hk(e.pf)}">${h(e.p)}</button>` : `<span class="zl-mono">${h(e.p || '—')}</span>`}</td>
            <td data-label="Job / Step">${e.jf && SC.exists(e.jf) ? `<button type="button" class="zl-lin-link" data-open-ref="${hk(e.jf)}">${h(e.j + (e.st ? '.' + e.st : ''))}</button>` : `<span class="zl-mono">${h(e.j ? e.j + (e.st ? '.' + e.st : '') : '—')}</span>`}</td>
            <td data-label="Via">${h(VIA_LABELS[e.v] || e.v)}</td>
            <td data-label="Evidence" class="zl-mono">${h(evidenceText(e) || '—')}</td>
          </tr>`).join('')}</tbody>
        </table></div>
      </div>`;
    })();

    const chipRow = (label, map, groupKey) => {
      if (!map.size) return '';
      const list = [...map.entries()].sort((a, b) => a[0].localeCompare(b[0]));
      const expanded = !!state.chipsExpanded[groupKey];
      const chips = list.slice(0, MAX_CHIPS).map(([name, ref], i) => {
        const extra = i >= PREVIEW_CHIPS ? ' zl-lin-chip-extra' : '';
        return ref && SC.exists(ref)
          ? `<button type="button" class="zl-lin-chip${extra}" data-open-ref="${hk(ref)}" title="Open ${hk(name)} on map">${h(name)}</button>`
          : `<span class="zl-lin-chip inert${extra}">${h(name)}</span>`;
      }).join('');
      const rest = list.length - MAX_CHIPS;
      const moreNote = rest > 0 ? `<span class="zl-cell-muted zl-lin-chip-extra" style="font-size:12px">+${rest.toLocaleString()} more in the tables below</span>` : '';
      const hiddenCount = list.length - PREVIEW_CHIPS;
      const toggleBtn = hiddenCount > 0
        ? `<button type="button" class="zl-lin-chip-toggle" data-chip-toggle="${groupKey}" data-more-count="${hiddenCount}" aria-expanded="${expanded ? 'true' : 'false'}">${expanded ? 'Show less' : `+${hiddenCount.toLocaleString()} more`}</button>`
        : '';
      return `<div class="zl-lin-chip-row${expanded ? ' expanded' : ''}" data-chip-group="${groupKey}">
        <span class="zl-lin-chip-lbl">${h(label)} (${list.length})</span>${chips}${moreNote}${toggleBtn}
      </div>`;
    };
    const chipsHtml = (progMap.size || jobMap.size) ? `
      <div class="zl-lin-chips">
        ${chipRow('Programs', progMap, 'prog')}
        ${chipRow('Jobs', jobMap, 'job')}
      </div>` : '';

    const canvasHtml = `
      <div class="zl-lin-canvas-card${state.full ? ' full' : ''}">
        <div class="zl-lin-canvas-bar">
          <span class="zl-lin-canvas-hint"><span class="zl-lin-legend"><span><i style="border:1px solid rgba(198,208,245,.4);background:var(--surface, #292c3c)"></i>File / table</span><span><i style="border:1px solid #ef9f76;background:rgba(239,159,118,.12)"></i>Program · job step</span></span> · Click a file or table to re-center, a program box for its evidence · Drag to move${hidden ? ` · ${hidden.toLocaleString()} ${hidden === 1 ? 'store' : 'stores'} left out of the diagram (at most ${MAX_PER_COLUMN} per column)` : ''}</span>
          <div class="zl-lin-zoom">
            <button type="button" id="zl-lin-zout" title="Zoom out" aria-label="Zoom out">−</button>
            <button type="button" id="zl-lin-zfit" class="zl-lin-zpct" title="Reset zoom to 100%" aria-label="Reset zoom to 100%"><span>${Math.round(state.zoom * 100)}%</span></button>
            <button type="button" id="zl-lin-zin" title="Zoom in" aria-label="Zoom in">+</button>
            <button type="button" id="zl-lin-zwhole" title="Zoom to show the whole diagram">Fit</button>
            <button type="button" id="zl-lin-full" title="${state.full ? 'Leave full screen (Esc)' : 'Show the diagram full screen'}">${state.full ? '✕ Exit full screen' : '⛶ Full screen'}</button>
          </div>
        </div>
        <div class="zl-lin-scroll">${svg}</div>
        ${edgeDetailHtml}
      </div>`;

    // keep where the diagram was scrolled when the same walk is drawn again
    // full screen: the layer outlives the redraw; else what renderLineage
    // read before it drew the page again
    const layer = document.getElementById('zl-lin-overlay');
    const oldScroll = layer && state.full ? layer.querySelector('.zl-lin-scroll') : null;
    const saved = state.savedScroll;
    state.savedScroll = null;
    let keep = null;
    if (state.scrollKey === viewKey) {
      if (oldScroll) keep = [oldScroll.scrollLeft, oldScroll.scrollTop];
      else if (saved && saved.key === viewKey) keep = saved.at;
    }
    state.scrollKey = viewKey;

    body.innerHTML = `
      ${trailHtml}
      <div class="zl-lin-hero">
        <div class="zl-lin-hero-title">
          ${kindBadge(center.kind)}
          <h2>${breakAtDots(center.name)}</h2>
          ${center.dbd ? `<span class="zl-lin-stat">DBD <b>${h(center.dbd)}</b></span>` : ''}
          ${center.cics_files?.length ? `<span class="zl-lin-stat">CICS <b>${h(center.cics_files.join(', '))}</b></span>` : ''}
        </div>
        <div class="zl-lin-stats">
          <span class="zl-lin-stat"><b>${res.up.nodes.length}</b> predecessor${res.up.nodes.length === 1 ? '' : 's'}</span>
          <span class="zl-lin-stat"><b>${res.down.nodes.length}</b> successor${res.down.nodes.length === 1 ? '' : 's'}</span>
          <span class="zl-lin-stat"><b>${progMap.size}</b> program${progMap.size === 1 ? '' : 's'}</span>
          <span class="zl-lin-stat"><b>${jobMap.size}</b> job${jobMap.size === 1 ? '' : 's'}</span>
          ${res.cycles.length ? `<span class="zl-lin-cycle" title="Cycle detected and guarded during traversal">Cycle (${res.cycles.length})</span>` : ''}
          ${center.ref && SC.exists(center.ref) ? `<button type="button" class="zl-back-btn" id="zl-lin-open-map">Show on map →</button>` : ''}
        </div>
      </div>
      ${chipsHtml}
      ${state.full ? '<div class="zl-lin-note">The diagram is shown full screen: press Esc or Exit full screen to come back.</div>' : canvasHtml}
      ${state.direction !== 'downstream' ? renderEdgeTable('Predecessors (Upstream Inputs)', res.up.edges, `No upstream input datasets or databases feed ${center.name}.`, api, 'zl-lin-up-pager', state.upPage) : ''}
      ${state.direction !== 'upstream' ? renderEdgeTable('Successors (Downstream Outputs)', res.down.edges, `No downstream datasets or databases are created from ${center.name}.`, api, 'zl-lin-down-pager', state.downPage) : ''}
    `;

    // Full screen: the diagram moves to a layer over the whole page (the
    // view's own box may not reach over the sidebar)
    let overlay = document.getElementById('zl-lin-overlay');
    const activeEl = document.activeElement;
    const wasInOverlay = Boolean(state.full && overlay && activeEl && overlay.contains?.(activeEl));
    const activeOverlayId = wasInOverlay ? (activeEl.id || '') : '';
    const activeEdgePair = wasInOverlay ? String(activeEl.dataset?.edgePair ?? activeEl.getAttribute?.('data-edge-pair') ?? '') : '';
    const activeNodeIdx = wasInOverlay ? String(activeEl.dataset?.nodeIdx ?? activeEl.getAttribute?.('data-node-idx') ?? '') : '';
    if (state.full) {
      if (!overlay) {
        overlay = document.createElement('div');
        overlay.id = 'zl-lin-overlay';
        overlay.setAttribute?.('role', 'dialog');
        overlay.setAttribute?.('aria-modal', 'true');
        overlay.setAttribute?.('aria-label', 'Data Lineage Diagram');
        overlay.addEventListener('keydown', (ev) => {
          if (ev.key !== 'Tab') return;
          const focusables = [...overlay.querySelectorAll(
            'button:not([disabled]):not([hidden]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
          )].filter((el) => {
            if (el.hidden || el.disabled) return false;
            if (typeof el.getBoundingClientRect === 'function') {
              const r = el.getBoundingClientRect();
              return r.width > 0 || r.height > 0;
            }
            return true;
          });
          if (!focusables.length) return;
          const first = focusables[0];
          const last = focusables[focusables.length - 1];
          const active = document.activeElement;
          if (ev.shiftKey) {
            if (active === first || !overlay.contains?.(active)) {
              ev.preventDefault();
              last.focus?.();
            }
          } else if (active === last || !overlay.contains?.(active)) {
            ev.preventDefault();
            first.focus?.();
          }
        });
        document.body.appendChild(overlay);
      }
      overlay.innerHTML = canvasHtml;
    } else if (overlay) {
      overlay.remove();
      overlay = null;
    }
    const roots = overlay ? [body, overlay] : [body];
    const $ = (sel) => roots.map((r) => r.querySelector(sel)).find(Boolean) || null;
    const $$ = (sel) => roots.flatMap((r) => [...r.querySelectorAll(sel)]);
    const onActivateKey = (el, fn) => {
      el.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter' || ev.key === ' ') {
          ev.preventDefault();
          fn();
        }
      });
    };

    // Bind the table pagers: the redraw keeps the table in view
    const pageTo = (id, set) => api.bindPager(body, id, (n) => {
      set(n);
      redraw();
      document.getElementById(id)?.closest('section')?.scrollIntoView({ block: 'start' });
    });
    pageTo('zl-lin-up-pager', (n) => { state.upPage = n; });
    pageTo('zl-lin-down-pager', (n) => { state.downPage = n; });
    // Bind collapsible Programs/Jobs chip rows
    $$('[data-chip-toggle]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const key = btn.dataset.chipToggle;
        const next = !state.chipsExpanded[key];
        state.chipsExpanded[key] = next;
        const row = btn.closest?.('.zl-lin-chip-row');
        if (row) row.classList.toggle('expanded', next);
        btn.setAttribute?.('aria-expanded', next ? 'true' : 'false');
        const more = Number(btn.dataset.moreCount || 0);
        btn.textContent = next ? 'Show less' : `+${more.toLocaleString()} more`;
      });
    });
    // Bind SVG nodes (re-center)
    $$('[data-node-idx]').forEach((el) => {
      const activate = () => {
        const idx = +el.dataset.nodeIdx;
        if (idx !== state.selected) {
          selectStore(idx);
          redraw();
        }
      };
      el.addEventListener('click', activate);
      onActivateKey(el, activate);
    });
    // Bind SVG edges (inspect pair) and sync hover across split cycle wire/pill layers
    const backEdgesByPair = new Map();
    $$('[data-edge-pair]').forEach((el) => {
      const activate = () => {
        const pair = el.dataset.edgePair;
        const opening = state.selectedPair !== pair;
        state.selectedPair = opening ? pair : null;
        if (opening && !state.full) state.scrollEdgeDetail = true;
        redraw();
      };
      el.addEventListener('click', activate);
      onActivateKey(el, activate);
    });
    $$('.zl-lin-edge-g.back[data-edge-pair]').forEach((el) => {
      const pair = el.dataset.edgePair;
      if (!backEdgesByPair.has(pair)) backEdgesByPair.set(pair, []);
      backEdgesByPair.get(pair).push(el);
    });
    for (const pairEls of backEdgesByPair.values()) {
      if (pairEls.length < 2) continue;
      for (const el of pairEls) {
        el.addEventListener('mouseenter', () => pairEls.forEach((x) => x.classList.add('hovered')));
        el.addEventListener('mouseleave', () => pairEls.forEach((x) => x.classList.remove('hovered')));
      }
    }
    $('#zl-lin-edge-close')?.addEventListener('click', () => {
      state.selectedPair = null;
      redraw();
    });
    // Bind breadcrumb trail
    $$('[data-trail-i]').forEach((el) => {
      el.addEventListener('click', () => {
        const pos = +el.dataset.trailI;
        const target = state.history[pos];
        state.history = state.history.slice(0, pos);
        selectStore(target, false);
        redraw();
      });
    });
    // Bind table store links & map links
    $$('[data-center-idx]').forEach((el) => {
      el.addEventListener('click', () => {
        selectStore(+el.dataset.centerIdx);
        redraw();
      });
    });
    // the map opens under the full-screen layer: leave it first
    const openInMap = (ref) => {
      if (state.full) {
        state.full = false;
        document.getElementById('zl-lin-overlay')?.remove();
      }
      api.openInMap(ref);
    };
    $$('[data-open-ref]').forEach((el) => {
      el.addEventListener('click', () => openInMap(el.dataset.openRef));
    });
    $('#zl-lin-open-map')?.addEventListener('click', () => openInMap(center.ref));
    // Bind zoom controls
    $('#zl-lin-zout')?.addEventListener('click', () => { state.userZoomed = true; state.zoom = Math.max(MIN_ZOOM, +(state.zoom - 0.15).toFixed(2)); redraw(); });
    $('#zl-lin-zin')?.addEventListener('click', () => { state.userZoomed = true; state.zoom = Math.min(MAX_ZOOM, +(state.zoom + 0.15).toFixed(2)); redraw(); });
    $('#zl-lin-zfit')?.addEventListener('click', () => { state.userZoomed = true; state.zoom = 1; redraw(); });
    const scroll = $('.zl-lin-scroll');
    $('#zl-lin-zwhole')?.addEventListener('click', () => {
      // the padding of the scroll box (14px a side) is left out
      state.userZoomed = true;
      const fit = Math.min((scroll.clientWidth - 30) / width, (scroll.clientHeight - 30) / height);
      state.zoom = Math.max(MIN_ZOOM, Math.min(1, +fit.toFixed(2)));
      redraw();
    });
    $('#zl-lin-full')?.addEventListener('click', () => { setFull(!state.full); });
    leaveFull = () => {
      // another view is shown now: only forget full screen
      if (body.isConnected === false) {
        state.full = false;
        document.getElementById('zl-lin-overlay')?.remove();
      }
      else setFull(false);
    };
    function setFull(on) {
      const wasFull = state.full;
      state.full = on;
      state.scrollKey = '';
      if (on && !wasFull) state.pendingFocus = 'overlay-open';
      else if (!on && wasFull) state.pendingFocus = 'overlay-close';
      redraw();
    }
    const frameDiagram = () => {
      if (!scroll || !scroll.clientWidth) return;
      const availW = scroll.clientWidth - 28;
      const svgEl = scroll.querySelector('svg');
      const focusTop = () => {
        if (!centerPos) return 0;
        const focalY = centerPos.y * state.zoom + 14;
        return focalY > 160 ? Math.max(0, Math.round(focalY - 120)) : 0;
      };
      // Auto-fit diagrams that are moderately wider than the scroll box while keeping text readable;
      // for very wide multi-hop diagrams, stay readable and center on the selected store card.
      if (availW > 0 && width > availW && state.zoom === 1 && !state.userZoomed && svgEl && typeof svgEl.setAttribute === 'function') {
        const fitW = availW / width;
        if (fitW >= AUTO_FIT_MIN) {
          state.zoom = Math.max(AUTO_FIT_MIN, Math.min(1, +fitW.toFixed(2)));
          svgEl.setAttribute('width', String(Math.round(width * state.zoom)));
          svgEl.setAttribute('height', String(Math.round(height * state.zoom)));
          const pctSpan = $('#zl-lin-zfit span');
          if (pctSpan) pctSpan.textContent = `${Math.round(state.zoom * 100)}%`;
          scroll.scrollLeft = 0;
          scroll.scrollTop = focusTop();
          return;
        }
      }
      const scaledW = Math.round(width * state.zoom);
      if (centerPos && availW > 0 && scaledW > availW) {
        const focalX = (centerPos.x + centerPos.w / 2) * state.zoom + 14;
        scroll.scrollLeft = Math.max(0, Math.round(focalX - scroll.clientWidth / 2));
      } else {
        scroll.scrollLeft = 0;
      }
      scroll.scrollTop = focusTop();
    };
    if (keep) [scroll.scrollLeft, scroll.scrollTop] = keep;
    else if (scroll) {
      if (scroll.clientWidth > 0) frameDiagram();
      else if (typeof requestAnimationFrame === 'function') requestAnimationFrame(frameDiagram);
    }
    bindPan(scroll);
    if (state.scrollEdgeDetail) {
      state.scrollEdgeDetail = false;
      if (!state.full) {
        body.querySelector('.zl-lin-edge-detail')?.scrollIntoView?.({ block: 'nearest' });
      }
    }
    if (state.pendingFocus === 'overlay-open') {
      state.pendingFocus = null;
      overlay?.querySelector('#zl-lin-full')?.focus?.();
    } else if (state.pendingFocus === 'overlay-close') {
      state.pendingFocus = null;
      body.querySelector('#zl-lin-full')?.focus?.();
    } else if (state.full && wasInOverlay) {
      const cssEsc = (val) => (typeof CSS !== 'undefined' && typeof CSS.escape === 'function'
        ? CSS.escape(val)
        : String(val).replace(/["\\]/g, '\\$&'));
      let target = null;
      if (activeOverlayId && /^[A-Za-z0-9_-]+$/.test(activeOverlayId)) {
        target = overlay?.querySelector?.(`#${activeOverlayId}`) || null;
      }
      if (!target && activeEdgePair) {
        const escPair = cssEsc(activeEdgePair);
        target = overlay?.querySelector?.(`[data-edge-pair="${escPair}"][tabindex="0"]`)
          || overlay?.querySelector?.(`[data-edge-pair="${escPair}"]`)
          || null;
        if (target && typeof target.getAttribute === 'function' && target.getAttribute('tabindex') === null) {
          target = null;
        }
      }
      if (!target && activeNodeIdx && /^\d+$/.test(activeNodeIdx)) {
        target = overlay?.querySelector?.(`[data-node-idx="${activeNodeIdx}"]`) || null;
      }
      (target || overlay?.querySelector?.('#zl-lin-full'))?.focus?.();
    }
  }

  // Drag the diagram's background to move around it (a click on a box or a
  // wire still opens it: a press that does not move is no drag).
  function bindPan(scroll) {
    if (!scroll || !scroll.addEventListener) return;
    let start = null;
    let suppressClick = null;
    let suppressTimer = null;
    const clearSuppressor = () => {
      if (suppressTimer !== null) {
        clearTimeout(suppressTimer);
        suppressTimer = null;
      }
      if (suppressClick) {
        scroll.removeEventListener?.('click', suppressClick, { capture: true });
        suppressClick = null;
      }
    };
    const unbindWindow = () => {
      if (typeof window.removeEventListener === 'function') {
        window.removeEventListener('mouseup', end);
        window.removeEventListener('blur', cancel);
      }
    };
    const end = () => {
      if (!start) return;
      const moved = start.moved;
      start = null;
      scroll.classList.remove('panning');
      unbindWindow();
      if (moved) {
        // the click that ends a drag opens nothing; expire if no click fires
        clearSuppressor();
        suppressClick = (e) => {
          e.stopPropagation();
          clearSuppressor();
        };
        scroll.addEventListener('click', suppressClick, { capture: true });
        suppressTimer = setTimeout(clearSuppressor, 0);
      }
    };
    const cancel = () => {
      if (!start) return;
      start = null;
      scroll.classList.remove('panning');
      unbindWindow();
    };
    scroll.addEventListener('mousedown', (ev) => {
      if (ev.button !== 0) return;
      start = { x: ev.clientX, y: ev.clientY, left: scroll.scrollLeft, top: scroll.scrollTop, moved: false };
      if (typeof window.addEventListener === 'function') {
        window.addEventListener('mouseup', end);
        window.addEventListener('blur', cancel);
      }
    });
    scroll.addEventListener('mousemove', (ev) => {
      if (!start) return;
      const dx = ev.clientX - start.x;
      const dy = ev.clientY - start.y;
      if (!start.moved && Math.abs(dx) + Math.abs(dy) < 4) return;
      start.moved = true;
      scroll.classList.add('panning');
      scroll.scrollLeft = start.left - dx;
      scroll.scrollTop = start.top - dy;
      ev.preventDefault();
    });
    scroll.addEventListener('mouseup', end);
    scroll.addEventListener('mouseleave', cancel);
  }

  const MIN_ZOOM = 0.3;
  const MAX_ZOOM = 1.8;
  // Esc leaves full screen: the shell's capture-phase key guard calls this
  // first (a listener here would never see Esc) and stops the key when it
  // answers true
  let leaveFull = null;
  // the shell calls this on every change of view: any view but this one
  // takes the layer down, without drawing this view again
  window.ZL_DROP_FULL_SCREEN = (nextView) => {
    if (nextView === 'lineage' || !state.full) return;
    state.full = false;
    document.getElementById('zl-lin-overlay')?.remove();
  };
  window.ZL_LEAVE_FULL_SCREEN = () => {
    if (!state.full || !leaveFull) return false;
    leaveFull();
    return true;
  };

  // ---------- Registration & cross-view helpers ----------
  window.ZL_EXTRA_VIEWS = Object.assign(window.ZL_EXTRA_VIEWS || {}, { lineage: renderLineage });
  window.ZL_OPEN_LINEAGE = (storeName, storeKind) => {
    state.history = [];
    const idx = findStoreIndexByName(storeName, storeKind);
    if (idx !== null) {
      selectStore(idx, false);
    } else {
      state.selected = null;
      state.selectedPair = null;
      state.kindFilter = 'all';
      state.query = String(storeName || '');
    }
    window.ZL_SHOW_VIEW?.('lineage');
  };
  window.ZL_LINEAGE_SUMMARY = (storeName, storeKind) => {
    const idx = findStoreIndexByName(storeName, storeKind);
    if (idx === null) return null;
    const s = stores[idx];
    return { idx, name: s.name, kind: s.kind, inCount: s.in || 0, outCount: s.out || 0 };
  };

  if (location.hash === '#view=lineage') window.ZL_SHOW_VIEW?.('lineage');
})();
