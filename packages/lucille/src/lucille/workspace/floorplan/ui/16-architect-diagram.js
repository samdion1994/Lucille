// lucille: the Architect diagram (graph.architect.diagram, from architect_diagram.py), drawn in the style
// of Archify (github.com/tt-a1i/archify; its look and palette are the reference, none of its code is
// here). Numbered lanes for where work runs (CICS, IMS TM and MQ, batch, shared copybooks), columns
// from what starts work to what it touches, nodes coloured by type and typed links. Each lane is laid
// out by the vendored ELK (layered, one partition per column); the columns are then lined up across
// lanes and the links routed between them. Clicking a part lights up what it touches and opens its
// passport in the details panel; the legend hides types and links; Style (Classic, Blueprint), Theme
// (light, dark) and Export (SVG, PNG). 15-architect.js mounts it as the Diagram half of its Diagram |
// Cards switch. Talks to the viewer only through window.Floorplan.
(() => {
  const SC = window.Floorplan;
  const A = SC && SC.graph.architect;
  const D = A && A.diagram;
  if (!D || !(D.nodes || []).length || typeof window.ELK !== 'function') return;
  const { h, fmt, plural } = SC;
  const nodes = D.nodes.map((n) => ({ ...n }));
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const edges = (D.edges || []).filter((e) => byId.has(e.from) && byId.has(e.to)).map((e, i) => ({ ...e, i }));
  const lanes = D.lanes || [];
  const groups = (D.groups || []).map((g) => ({ ...g }));

  const TONE = { channel: 'frontend', program: 'backend', job: 'cloud', store: 'database', queue: 'messagebus', copybook: 'security', outside: 'external' };
  const TYPES = [['channel', 'channel'], ['program', 'program'], ['job', 'batch job'], ['store', 'data store'], ['queue', 'queue'], ['copybook', 'copybook'], ['outside', 'outside']];
  const LINKS = [
    ['starts', 'starts', 'var(--arrow-emphasis)', 'solid'], ['control', 'CALL / XCTL / LINK', 'var(--arrow)', 'solid'], ['dynamic', 'dynamic call', 'var(--arrow)', 'dotted'],
    ['reads', 'reads', 'var(--database)', 'dashed'], ['writes', 'writes', 'var(--database)', 'solid'], ['messages', 'messages', 'var(--messagebus)', 'solid'],
    ['unproven', 'not proven', 'var(--security)', 'dashed'], ['copy', 'copybook uses', 'var(--security)', 'dotted'],
  ];
  const MARK = { starts: 'var(--arrow-emphasis)', control: 'var(--arrow)', dynamic: 'var(--arrow)', reads: 'var(--database)', writes: 'var(--database)', uses: 'var(--arrow)', messages: 'var(--messagebus)', same: 'var(--arrow)', unproven: 'var(--security)' };
  const MONO = '"JetBrains Mono", ui-monospace, Consolas, monospace';

  // Every diagram rule is scoped to .zdv / .zd so an exported SVG carries the same look.
  const DIA_CSS = `
.zdv { --bg: #020617; --dot: rgba(148,163,184,.16); --text: #f8fafc; --muted: #94a3b8; --dim: #64748b; --panel: rgba(15,23,42,.82); --line: #1e293b;
  --lane-fill: rgba(15,23,42,.42); --lane-stroke: #334155; --arrow: #94a3b8; --arrow-emphasis: #34d399; --mask: #0f172a; --fillmix: 13%; --rx: 8px;
  --frontend: #22d3ee; --backend: #34d399; --database: #a78bfa; --cloud: #fbbf24; --security: #fb7185; --messagebus: #fb923c; --external: #94a3b8; }
.zdv[data-theme="light"] { --bg: #f4f5f7; --dot: #dfe4ea; --text: #111827; --muted: #5b6474; --dim: #8b94a3; --panel: rgba(255,255,255,.94); --line: #e5e7eb;
  --lane-fill: rgba(255,255,255,.72); --lane-stroke: #cbd5e1; --arrow: #64748b; --arrow-emphasis: #059669; --mask: #ffffff; --fillmix: 9%;
  --frontend: #0891b2; --backend: #059669; --database: #7c3aed; --cloud: #d97706; --security: #e11d48; --messagebus: #ea580c; --external: #64748b; }
.zdv[data-preset="blueprint"] { --bg: #06131f; --dot: #17425a; --text: #e3f6ff; --muted: #91b8ca; --dim: #557e92; --panel: rgba(7,27,43,.92); --line: #27627f;
  --lane-fill: rgba(10,43,66,.36); --lane-stroke: #34799a; --mask: #0a2031; --arrow: #78a3b7; --arrow-emphasis: #64dfc1; --rx: 2px;
  --frontend: #66d9ef; --backend: #69dfbd; --database: #b4a8ff; --cloud: #ffd166; --security: #ff8da1; --messagebus: #ffad66; --external: #a7cad9; }
.zdv[data-preset="blueprint"][data-theme="light"] { --bg: #edf7fa; --dot: #b5d5e1; --text: #123344; --muted: #4e7486; --dim: #86a6b4; --panel: rgba(249,253,255,.94); --line: #78aabd;
  --lane-fill: rgba(210,232,240,.42); --lane-stroke: #83b2c4; --mask: #f9fdff; --arrow: #6d93a5; --arrow-emphasis: #087f69; --fillmix: 9%;
  --frontend: #087f9c; --backend: #08755f; --database: #6757a8; --cloud: #a86609; --security: #b32f50; --messagebus: #b65120; --external: #506f7e; }
.zd { font-family: ${MONO}; }
.zd text { font-family: ${MONO}; }
.zd .bg { fill: var(--bg); }
.zd .dots circle { fill: var(--dot); }
.zd .dots path { stroke: var(--dot); stroke-width: 1; fill: none; }
.zd .band { fill: var(--lane-fill); stroke: var(--lane-stroke); stroke-width: 1; }
.zd[data-preset="blueprint"] .band { stroke-dasharray: 5 4; }
.zd .num { fill: var(--mask); stroke: var(--lane-stroke); }
.zd .ln { fill: var(--text); font-size: 10px; font-weight: 700; }
.zd .lh { fill: var(--muted); font-size: 10px; font-weight: 700; letter-spacing: .12em; }
.zd .note { fill: var(--dim); font-size: 9.5px; }
.zd .colh { fill: var(--dim); font-size: 9.5px; font-weight: 700; letter-spacing: .2em; }
.zd .grp rect { fill: color-mix(in srgb, var(--database) 4%, transparent); stroke: color-mix(in srgb, var(--database) 45%, var(--lane-stroke)); stroke-dasharray: 4 3; }
.zd .grp text { fill: var(--database); font-size: 9px; font-weight: 700; letter-spacing: .14em; }
.zd .node { cursor: pointer; transition: opacity .16s; }
.zd .node .nb { stroke-width: 1.25; }
.zd .node:hover .nb { stroke-width: 2; }
.zd .node .lb { fill: var(--text); font-weight: 650; }
.zd .node .sb { fill: var(--muted); font-size: 10px; }
.zd .node .sig { font-size: 8.5px; font-weight: 700; letter-spacing: .14em; }
.zd .node .pill rect { fill: var(--mask); stroke-width: .8; }
.zd .node .pill text { font-size: 8.5px; font-weight: 700; letter-spacing: .06em; }
.zd .node .cp rect { stroke-width: .9; }
.zd .node .cp text { fill: var(--text); font-size: 9.5px; font-weight: 600; }
.zd .edge { transition: opacity .16s; }
.zd .edge .p { fill: none; stroke-width: 1.4; }
.zd .edge .hit { fill: none; stroke: transparent; stroke-width: 10; }
.zd .edge .lbm { fill: var(--mask); stroke: var(--lane-stroke); stroke-width: .7; }
.zd .edge text { font-size: 8.5px; font-weight: 700; letter-spacing: .06em; }
.zd .edge .soft { display: none; }
.zd.focus .edge.on .soft { display: inline; }
.zd .e-starts .p { stroke: var(--arrow-emphasis); stroke-width: 1.8; } .zd .e-starts text { fill: var(--arrow-emphasis); }
.zd .e-control .p, .zd .e-same .p { stroke: var(--arrow); } .zd .e-control text, .zd .e-same text { fill: var(--arrow); }
.zd .e-dynamic .p { stroke: var(--arrow); stroke-dasharray: 2 3; } .zd .e-dynamic text { fill: var(--arrow); }
.zd .e-uses .p { stroke: var(--arrow); stroke-dasharray: 3 3; }
.zd .e-reads .p { stroke: var(--database); stroke-dasharray: 5 4; opacity: .85; } .zd .e-reads text { fill: var(--database); }
.zd .e-writes .p { stroke: var(--database); stroke-width: 1.7; } .zd .e-writes text { fill: var(--database); }
.zd .e-messages .p { stroke: var(--messagebus); stroke-width: 1.7; } .zd .e-messages text { fill: var(--messagebus); }
.zd .e-unproven .p { stroke: var(--security); stroke-dasharray: 6 4; stroke-width: 1.5; } .zd .e-unproven text { fill: var(--security); }
.zd .e-copy .p { stroke: var(--security); stroke-dasharray: 1.5 3; stroke-width: 1.3; }
.zd .e-copy { display: none; }
.zd.copies .e-copy { display: inline; }
.zd.focus .node:not(.on):not(.rel), .zd.focus .edge:not(.on), .zd.focus .grp { opacity: .14; }
.zd.focus .node.on .nb { stroke-width: 2.6; }
.zd.focus .edge.on .p { stroke-width: 2.4; }
.zd .off { display: none !important; }
`;
  const style = document.createElement('style');
  style.textContent = DIA_CSS + `
#zl-arch.dia { overflow: hidden; display: flex; flex-direction: column; gap: 10px; padding-bottom: 8px; }
#zl-arch.dia > .cards { display: none; }
#zl-arch .dia-host { flex: 1; min-height: 0; display: flex; flex-direction: column; }
#zl-arch .dia-host[hidden] { display: none; }
#zl-dia { flex: 1; min-height: 0; display: flex; flex-direction: column; border: 1px solid var(--line); border-radius: 14px; overflow: hidden; background: var(--bg); color: var(--text); font-family: ${MONO}; }
#zl-dia[data-preset="blueprint"] { border-radius: 4px; }
#zl-dia .tools { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; padding: 8px 10px; border-bottom: 1px solid var(--line); background: var(--panel); }
#zl-dia .tools .grow { flex: 1; }
#zl-dia .tools .msg { font-size: 11px; color: var(--muted); }
#zl-dia button { font: 500 11.5px/1 ${MONO}; color: var(--text); padding: 7px 10px; border-radius: var(--rx); border: 1px solid var(--lane-stroke); background: var(--mask); cursor: pointer; }
#zl-dia button:hover { border-color: var(--muted); }
#zl-dia button:focus-visible { outline: 2px solid var(--frontend); outline-offset: 1px; }
#zl-dia .scroll { flex: 1; min-height: 0; overflow: auto; }
#zl-dia .scroll svg { display: block; margin: 0 auto; }
#zl-dia .legend { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 12px; padding: 8px 12px; border-top: 1px solid var(--line); background: var(--panel); font: 500 10.5px/1.2 ${MONO}; color: var(--muted); }
#zl-dia .legend b { font-weight: 700; letter-spacing: .12em; color: var(--text); font-size: 9.5px; }
#zl-dia .legend button { display: inline-flex; align-items: center; gap: 6px; border: 0; background: transparent; padding: 2px 0; color: var(--muted); font-size: 10.5px; }
#zl-dia .legend button[aria-pressed="false"] { opacity: .4; text-decoration: line-through; }
#zl-dia .sw { width: 13px; height: 10px; border-radius: 3px; border: 1.5px solid; }
#zl-dia .lk { width: 22px; height: 0; border-top: 2px solid; }
#zl-dia .wait { padding: 40px; color: var(--muted); font-size: 12px; }
.zl-pass .stats { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; }
.zl-pass .stats div { border: 1px solid rgba(var(--ink), .1); border-radius: 9px; padding: 7px 8px; }
.zl-pass .stats b { display: block; font: 700 16px/1.1 var(--mono); }
.zl-pass .stats span { font-size: 11px; color: var(--text-2); }
.zl-pass .chips { display: flex; flex-wrap: wrap; gap: 4px; }
.zl-pass .chip { font-family: var(--mono); font-size: 11px; padding: 2px 7px; border-radius: 5px; background: rgba(var(--ink), .06); }
.zl-pass .acts { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.zl-pass .acts button { border: 0; border-radius: 8px; padding: 6px 10px; font: inherit; font-size: 12px; background: rgba(var(--ink), .07); color: var(--text); cursor: pointer; }
.zl-pass .acts button[aria-pressed="true"] { outline: 2px solid var(--accent); }
.zl-pass .why { font-size: 12px; color: var(--text-2); margin: 6px 0 0; }
`;
  document.head.appendChild(style);

  // ---------- sizes ----------
  const ctx = document.createElement('canvas').getContext('2d');
  /** Width of *s* in JetBrains Mono at *size* px and *weight*. */
  function tw(s, size, weight = 600) {
    if (!ctx) return String(s).length * size * 0.61;
    ctx.font = `${weight} ${size}px ${MONO}`;
    return ctx.measureText(String(s)).width;
  }
  /** *s* cut with an ellipsis to fit *w* px. */
  function fitText(s, w, size, weight = 400) {
    s = String(s || '');
    if (tw(s, size, weight) <= w) return s;
    let lo = 0, hi = s.length;
    while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (tw(s.slice(0, mid) + '…', size, weight) <= w) lo = mid; else hi = mid - 1; }
    return s.slice(0, lo) + '…';
  }
  const compact = (n) => n.type === 'store' && n.kind !== 'cics' && !n.tag?.startsWith('Not');
  const chipText = (c) => c.label + (c.calls && c.calls.length ? ' › ' + c.calls.join(' › ') : '');
  const chipW = (c) => tw(chipText(c), 9.5) + 16;
  function size(n) {
    if (n.type === 'job') {
      const chips = (n.chips || []).reduce((s, c) => s + chipW(c) + 6, 0) + (n.more ? 40 : 0) + 18;
      const head = 12 + tw((n.tag || 'Job').toUpperCase(), 8.5, 700) + 10 + tw(n.label, 13, 650) + 12;
      n.w = Math.round(Math.min(460, Math.max(260, chips, head + 90)));
      n.h = (n.chips || []).length ? 54 : 38;
    } else if (compact(n)) { n.w = 210; n.h = 34; }
    else if (n.type === 'program') { n.w = 210; n.h = 58; }
    else { n.w = 200; n.h = 54; }
  }
  nodes.forEach(size);

  // ---------- layout ----------
  const COL_GAP = 64, SUB_GAP = 46, LANE_GAP = 14, LANE_TOP = 40, LANE_BOTTOM = 16, X0 = 40, TOP = 34, GROUP_TOP = 18, GROUP_PAD = 8;
  let W = 0, H = 0, laid = null;
  const laneOf = (id) => byId.get(id)?.lane;

  async function layout() {
    const elk = new window.ELK();
    const flowLanes = lanes.filter((l) => l.id !== 'copy');
    const results = await Promise.all(flowLanes.map((l) => {
      const ns = nodes.filter((n) => n.lane === l.id);
      const ids = new Set(ns.map((n) => n.id));
      const seen = new Set();
      const es = edges.filter((e) => e.kind !== 'copy' && ids.has(e.from) && ids.has(e.to) && !seen.has(e.from + '>' + e.to) && seen.add(e.from + '>' + e.to));
      return elk.layout({
        id: 'lane-' + l.id,
        layoutOptions: {
          'elk.algorithm': 'layered', 'elk.direction': 'RIGHT', 'elk.partitioning.activate': 'true',
          'elk.separateConnectedComponents': 'false', 'elk.spacing.nodeNode': '16',
          'elk.layered.spacing.nodeNodeBetweenLayers': '56', 'elk.layered.nodePlacement.strategy': 'NETWORK_SIMPLEX',
          'elk.layered.considerModelOrder.strategy': 'NODES_AND_EDGES',
        },
        children: ns.map((n) => ({ id: n.id, width: n.w, height: n.h, layoutOptions: { 'elk.partitioning.partition': String(n.col) } })),
        edges: es.map((e) => ({ id: 'e' + e.i, sources: [e.from], targets: [e.to] })),
      }).then((g) => ({ lane: l, g }));
    }));
    // sub-columns: the distinct x positions ELK gave the nodes of one column, per lane
    const sub = new Map(); // node id -> index of its sub-column
    const subCount = [1, 1, 1, 1];
    const subW = [[0], [0], [0], [0]];
    const raw = new Map();
    for (const { g } of results) {
      for (const c of g.children || []) raw.set(c.id, { x: c.x, y: c.y });
      for (let col = 0; col < 4; col++) {
        const xs = [...new Set((g.children || []).filter((c) => byId.get(c.id).col === col).map((c) => Math.round(c.x)))].sort((a, b) => a - b);
        subCount[col] = Math.max(subCount[col], xs.length || 1);
        for (const c of g.children || []) {
          const n = byId.get(c.id);
          if (n.col !== col) continue;
          const k = xs.indexOf(Math.round(c.x));
          sub.set(c.id, k);
          subW[col][k] = Math.max(subW[col][k] || 0, n.w);
        }
      }
    }
    const colX = [];
    let x = X0;
    for (let col = 0; col < 4; col++) {
      colX[col] = x;
      const widths = Array.from({ length: subCount[col] }, (_, k) => subW[col][k] || 0);
      const w = widths.reduce((s, v) => s + v, 0) + SUB_GAP * Math.max(0, widths.filter(Boolean).length - 1);
      x += w ? w + COL_GAP : 0;
      colX[col + 1] = x;
    }
    const right = Math.max(x - COL_GAP, X0 + 600);
    const subX = (col, k) => { let v = colX[col]; for (let i = 0; i < k; i++) v += (subW[col][i] || 0) + SUB_GAP; return v; };
    let y = TOP;
    const laneBoxes = [];
    for (const l of lanes) {
      const ns = nodes.filter((n) => n.lane === l.id);
      const top = y;
      let bottom = top + LANE_TOP;
      if (l.id === 'copy') {
        let cx = colX[1], cy = top + LANE_TOP;
        for (const n of ns) {
          if (cx + n.w > right && cx > colX[1]) { cx = colX[1]; cy += n.h + 16; }
          n.x = cx; n.y = cy; cx += n.w + 24;
          bottom = Math.max(bottom, n.y + n.h);
        }
      } else {
        const stacks = new Map();
        for (const n of ns) {
          n.x = subX(n.col, sub.get(n.id) || 0);
          const key = n.col + ':' + (sub.get(n.id) || 0);
          if (!stacks.has(key)) stacks.set(key, []);
          stacks.get(key).push(n);
        }
        for (const list of stacks.values()) bottom = Math.max(bottom, stack(list, raw, top + LANE_TOP));
      }
      laneBoxes.push({ lane: l, y: top, h: bottom + LANE_BOTTOM - top });
      y = bottom + LANE_BOTTOM + LANE_GAP;
    }
    for (const g of groups) {
      const ms = nodes.filter((n) => n.group === g.id);
      if (!ms.length) { g.hidden = true; continue; }
      g.x = Math.min(...ms.map((n) => n.x)) - 10;
      g.y = Math.min(...ms.map((n) => n.y)) - GROUP_TOP;
      g.w = Math.max(...ms.map((n) => n.x + n.w)) + 10 - g.x;
      g.h = Math.max(...ms.map((n) => n.y + n.h)) + GROUP_PAD - g.y;
    }
    W = right + 40;
    H = y - LANE_GAP + 12;
    laid = { colX, laneBoxes, right };
  }
  /** Stack one sub-column top to bottom in ELK's order, keeping ELK's heights where there is room;
   *  the stores of one group stay together under the group's heading. Returns the bottom. */
  function stack(list, raw, top) {
    const gy = new Map();
    for (const n of list) if (n.group) gy.set(n.group, Math.min(gy.get(n.group) ?? Infinity, raw.get(n.id)?.y ?? 0));
    list.sort((a, b) => ((a.group ? gy.get(a.group) : raw.get(a.id)?.y ?? 0) - (b.group ? gy.get(b.group) : raw.get(b.id)?.y ?? 0))
      || ((raw.get(a.id)?.y ?? 0) - (raw.get(b.id)?.y ?? 0)));
    let cursor = top, open = null;
    for (const n of list) {
      if (n.group !== open) {
        if (open) cursor += GROUP_PAD + 6;
        if (n.group) cursor += GROUP_TOP;
        open = n.group || null;
      }
      n.y = Math.max(cursor, top + (raw.get(n.id)?.y ?? 0) * 0.85);
      cursor = n.y + n.h + (n.group ? 8 : 14);
    }
    return cursor - (open ? 8 : 14) + (open ? GROUP_PAD : 0);
  }

  // ---------- routing ----------
  function ports() {
    const side = new Map();
    const put = (id, s, e, other) => { const k = id + '|' + s; if (!side.has(k)) side.set(k, []); side.get(k).push({ e, other }); };
    for (const e of edges) {
      if (e.kind === 'copy') continue;
      const a = byId.get(e.from), b = byId.get(e.to);
      if (a.x + a.w <= b.x - 4) { e.sa = 'r'; e.sb = 'l'; }
      else if (b.x + b.w <= a.x - 4) { e.sa = 'l'; e.sb = 'r'; }
      else { e.sa = 'r'; e.sb = 'r'; e.loop = true; }
      put(a.id, e.sa, e, b); put(b.id, e.sb, e, a);
    }
    for (const [k, list] of side) {
      const [id, s] = [k.slice(0, k.lastIndexOf('|')), k.slice(k.lastIndexOf('|') + 1)];
      const n = byId.get(id);
      list.sort((p, q) => (p.other.y + p.other.h / 2) - (q.other.y + q.other.h / 2));
      list.forEach((p, i) => {
        const yy = list.length === 1 ? n.y + n.h / 2 : n.y + 8 + (n.h - 16) * i / (list.length - 1);
        const xx = s === 'r' ? n.x + n.w : n.x;
        if (p.e.from === id && !p.e.p0) { p.e.p0 = [xx, yy]; p.e.i0 = i; p.e.k0 = list.length; } else { p.e.p1 = [xx, yy]; p.e.i1 = i; p.e.k1 = list.length; }
      });
    }
  }
  function route(e) {
    const [sx, sy] = e.p0, [tx, ty] = e.p1;
    const spread = ((e.i1 ?? 0) - ((e.k1 ?? 1) - 1) / 2) * 5 + ((e.i0 ?? 0) - ((e.k0 ?? 1) - 1) / 2) * 3;
    if (e.loop) {
      const gx = Math.max(sx, tx) + 22 + Math.abs(spread);
      return [[sx, sy], [gx, sy], [gx, ty], [tx, ty]];
    }
    if (Math.abs(sy - ty) < 1) return [[sx, sy], [tx, ty]];
    const dir = tx > sx ? 1 : -1;
    const mx = (Math.abs(tx - sx) > 180 ? tx - 28 * dir : (sx + tx) / 2) + spread;
    return [[sx, sy], [mx, sy], [mx, ty], [tx, ty]];
  }
  function rounded(pts, r = 8) {
    let d = `M${pts[0][0]},${pts[0][1]}`;
    for (let i = 1; i < pts.length - 1; i++) {
      const [x0, y0] = pts[i - 1], [x1, y1] = pts[i], [x2, y2] = pts[i + 1];
      const d1 = Math.hypot(x1 - x0, y1 - y0), d2 = Math.hypot(x2 - x1, y2 - y1);
      const rr = Math.min(r, d1 / 2, d2 / 2);
      if (rr < 0.5) { d += ` L${x1},${y1}`; continue; }
      d += ` L${x1 - (x1 - x0) / d1 * rr},${y1 - (y1 - y0) / d1 * rr} Q${x1},${y1} ${x1 + (x2 - x1) / d2 * rr},${y1 + (y2 - y1) / d2 * rr}`;
    }
    const l = pts[pts.length - 1];
    return d + ` L${l[0]},${l[1]}`;
  }
  function copyPath(e) {
    const a = byId.get(e.from), b = byId.get(e.to);
    const sx = a.x + a.w / 2, sy = a.y, tx = b.x + Math.min(b.w / 2, 60), ty = b.y + b.h;
    return `M${sx},${sy} C${sx},${sy - 70} ${tx},${ty + 70} ${tx},${ty}`;
  }

  // ---------- drawing ----------
  const SOFT = new Set(['reads', 'writes', 'uses']);
  function edgeSvg(e) {
    const pts = e.kind === 'copy' ? null : route(e);
    const d = pts ? rounded(pts) : copyPath(e);
    const mk = MARK[e.kind] ? ` marker-end="url(#zd-m-${e.kind})"` : '';
    let s = `<g class="edge e-${e.kind}" data-e="${e.i}"><path class="hit" d="${d}"/><path class="p" d="${d}"${mk}/>`;
    if (e.label && pts) {
      let best = -1, bi = 0;
      for (let i = 0; i < pts.length - 1; i++) { const L = Math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]); if (L > best) { best = L; bi = i; } }
      const at = [(pts[bi][0] + pts[bi + 1][0]) / 2, (pts[bi][1] + pts[bi + 1][1]) / 2];
      const label = String(e.label).toUpperCase();
      const w = tw(label, 8.5, 700) + 10;
      s += `<g${SOFT.has(e.kind) ? ' class="soft"' : ''}><rect class="lbm" x="${at[0] - w / 2}" y="${at[1] - 8}" width="${w}" height="16" rx="7"/><text x="${at[0]}" y="${at[1] + 3}" text-anchor="middle">${h(label)}</text></g>`;
    }
    if (e.note) s += `<title>${h(e.note)}</title>`;
    return s + '</g>';
  }
  function nodeSvg(n) {
    const tone = `var(--${TONE[n.type] || 'external'})`;
    const fill = `color-mix(in srgb, ${tone} var(--fillmix), var(--mask))`;
    const stroke = `color-mix(in srgb, ${tone} 75%, var(--mask))`;
    const tip = [n.label, n.sub].filter(Boolean).join(' · ');
    let s = `<g class="node t-${n.type}" data-id="${h(n.id)}" tabindex="0" role="button" aria-label="${h(tip)}"><title>${h(tip)}</title>`;
    s += `<rect class="nb" x="${n.x}" y="${n.y}" width="${n.w}" height="${n.h}" rx="var(--rx)" style="fill:${fill};stroke:${stroke}"/>`;
    s += `<rect x="${n.x}" y="${n.y + 6}" width="3" height="${n.h - 12}" rx="1.5" style="fill:${tone}"/>`;
    let pill = '';
    if (compact(n)) {
      pill = n.tag || '';
      s += `<text class="lb" x="${n.x + 12}" y="${n.y + n.h / 2 + 4}" font-size="11.5">${h(fitText(n.label, n.w - 24 - (pill ? tw(pill.toUpperCase(), 8.5, 700) + 18 : 0), 11.5, 650))}</text>`;
    } else if (n.type === 'job') {
      const sig = (n.tag || 'Job').toUpperCase();
      const sw = tw(sig, 8.5, 700);
      s += `<text class="sig" x="${n.x + 12}" y="${n.y + 20}" style="fill:${tone}">${h(sig)}</text>`;
      s += `<text class="lb" x="${n.x + 22 + sw}" y="${n.y + 21}" font-size="13">${h(n.label)}</text>`;
      const subX = n.x + 32 + sw + tw(n.label, 13, 650);
      if (n.sub) s += `<text class="sb" x="${subX}" y="${n.y + 21}">${h(fitText(n.sub, n.x + n.w - 10 - subX, 10))}</text>`;
      let cx = n.x + 12;
      for (const c of n.chips || []) {
        const w = chipW(c);
        s += `<g class="cp"><rect x="${cx}" y="${n.y + 30}" width="${w}" height="17" rx="5" style="fill:color-mix(in srgb, var(--backend) 14%, var(--mask));stroke:color-mix(in srgb, var(--backend) 60%, var(--mask))"/><text x="${cx + 8}" y="${n.y + 42}">${h(chipText(c))}</text></g>`;
        cx += w + 6;
      }
      if (n.more) s += `<text class="sb" x="${cx + 2}" y="${n.y + 42}">+${n.more}</text>`;
    } else {
      const big = n.h >= 56;
      const [y1, y2, y3] = big ? [17, 34, 49] : [15, 31, 45];
      const sig = String(n.tag || n.type).toUpperCase();
      pill = n.loc ? `${fmt(n.loc)} LOC` : (n.type === 'copybook' ? n.tag : '');
      const sigShown = n.type === 'copybook' ? 'COPYBOOK' : sig;
      s += `<text class="sig" x="${n.x + 12}" y="${n.y + y1}" style="fill:${tone}">${h(sigShown)}</text>`;
      s += `<text class="lb" x="${n.x + 12}" y="${n.y + y2}" font-size="13">${h(fitText(n.label, n.w - 22, 13, 650))}</text>`;
      if (n.sub) s += `<text class="sb" x="${n.x + 12}" y="${n.y + y3}">${h(fitText(n.sub, n.w - 22, 10))}</text>`;
    }
    if (pill) {
      const label = String(pill).toUpperCase();
      const w = tw(label, 8.5, 700) + 10, ty = compact(n) ? n.y + (n.h - 15) / 2 : n.y + 6;
      s += `<g class="pill"><rect x="${n.x + n.w - w - 7}" y="${ty}" width="${w}" height="15" rx="4" style="stroke:${stroke}"/><text x="${n.x + n.w - w / 2 - 7}" y="${ty + 10.5}" text-anchor="middle" style="fill:${tone}">${h(label)}</text></g>`;
    }
    return s + '</g>';
  }
  function svgMarkup() {
    const { colX, laneBoxes, right } = laid;
    let s = `<defs>${Object.entries(MARK).map(([k, c]) => `<marker id="zd-m-${k}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,1 L10,5 L0,9 z" style="fill:${c}"/></marker>`).join('')}
      <pattern id="zd-dots" width="18" height="18" patternUnits="userSpaceOnUse" class="dots"><circle cx="1" cy="1" r="1"/></pattern>
      <pattern id="zd-grid" width="24" height="24" patternUnits="userSpaceOnUse" class="dots"><path d="M24 0H0V24"/></pattern></defs>`;
    s += `<rect class="bg" x="0" y="0" width="${W}" height="${H}"/><rect x="0" y="0" width="${W}" height="${H}" fill="url(#${preset === 'blueprint' ? 'zd-grid' : 'zd-dots'})"/>`;
    D.columns.forEach((t, col) => {
      const a = colX[col], b = colX[col + 1] - (colX[col + 1] > a ? COL_GAP : 0);
      if (b > a) s += `<text class="colh" x="${(a + b) / 2}" y="${TOP - 12}" text-anchor="middle">${h(t.toUpperCase())}</text>`;
    });
    for (const { lane, y, h: lh } of laneBoxes) {
      const title = lane.title.toUpperCase();
      s += `<g class="lane"><rect class="band" x="16" y="${y}" width="${right + 8}" height="${lh}" rx="12"/>`;
      s += `<rect class="num" x="28" y="${y + 9}" width="24" height="16" rx="4"/><text class="ln" x="40" y="${y + 21}" text-anchor="middle">${String(lane.n).padStart(2, '0')}</text>`;
      s += `<text class="lh" x="60" y="${y + 21}">${h(title)}</text><text class="note" x="${60 + tw(title, 10, 700) + title.length * 1.2 + 12}" y="${y + 21}">${h(lane.sub)} · ${h(plural(lane.count, 'part'))}</text></g>`;
    }
    for (const g of groups) if (!g.hidden) s += `<g class="grp" data-g="${h(g.id)}"><rect x="${g.x}" y="${g.y}" width="${g.w}" height="${g.h}" rx="8"/><text x="${g.x + 10}" y="${g.y + 12}">${h(g.label.toUpperCase())}</text></g>`;
    s += edges.map(edgeSvg).join('');
    s += nodes.map(nodeSvg).join('');
    return s;
  }

  // ---------- state: style, theme, focus, legend ----------
  const get = (k, d) => { try { return SC.store.get(k, d); } catch { return d; } };
  const set = (k, v) => { try { SC.store.set(k, v); } catch { /* the browser keeps nothing */ } };
  let preset = get('zl-dia-preset', 'classic');
  let themePick = get('zl-dia-theme', 'map'); // 'map' follows the viewer's theme
  const offTypes = new Set(get('zl-dia-off-types', []));
  const offLinks = new Set(get('zl-dia-off-links', ['copy']));
  let focused = null, reach = null, scale = 1, userZoom = false;
  let host = null, el = null, svg = null, ctxRef = {};
  let ours = false, shown = false; // the panel showing is the diagram's own
  const theme = () => (themePick === 'map' ? (document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark') : themePick);

  function applyLook() {
    if (!el) return;
    for (const x of [el, svg]) { if (!x) continue; x.setAttribute('data-theme', theme()); x.setAttribute('data-preset', preset); }
    el.querySelector('[data-act="style"]').textContent = 'Style: ' + (preset === 'blueprint' ? 'Blueprint' : 'Classic');
    el.querySelector('[data-act="theme"]').textContent = 'Theme: ' + (themePick === 'map' ? `Map (${theme()})` : themePick === 'light' ? 'Light' : 'Dark');
    const bg = svg?.querySelector('rect[fill^="url"]');
    if (bg) bg.setAttribute('fill', `url(#${preset === 'blueprint' ? 'zd-grid' : 'zd-dots'})`);
  }
  new MutationObserver(() => { if (themePick === 'map') applyLook(); }).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

  function applyLegend() {
    if (!svg) return;
    svg.querySelectorAll('.node').forEach((g) => g.classList.toggle('off', offTypes.has(byId.get(g.dataset.id)?.type)));
    svg.querySelectorAll('.edge').forEach((g) => {
      const e = edges[+g.dataset.e];
      const hidden = (offLinks.has(e.kind) && e.kind !== 'copy') || offTypes.has(byId.get(e.from).type) || offTypes.has(byId.get(e.to).type);
      g.classList.toggle('off', hidden);
    });
    svg.querySelectorAll('.grp').forEach((g) => g.classList.toggle('off', nodes.every((n) => n.group !== g.dataset.g || offTypes.has(n.type))));
    svg.classList.toggle('copies', !offLinks.has('copy'));
    el.querySelectorAll('.legend [data-t]').forEach((b) => b.setAttribute('aria-pressed', String(!offTypes.has(b.dataset.t))));
    el.querySelectorAll('.legend [data-k]').forEach((b) => b.setAttribute('aria-pressed', String(!offLinks.has(b.dataset.k))));
  }

  /** Every node *dir* ('up' or 'down') of *id* along the links (copybook uses left out). */
  function reachOf(id, dir) {
    const seen = new Set([id]), todo = [id], via = new Set();
    while (todo.length) {
      const x = todo.shift();
      for (const e of edges) {
        if (e.kind === 'copy') continue;
        const [a, b] = dir === 'down' ? [e.from, e.to] : [e.to, e.from];
        if (a === x) { via.add(e.i); if (!seen.has(b)) { seen.add(b); todo.push(b); } }
      }
    }
    return { nodes: seen, edges: via };
  }
  function mark() {
    if (!svg) return;
    svg.classList.toggle('focus', !!focused);
    svg.querySelectorAll('.node').forEach((g) => g.classList.remove('on', 'rel'));
    svg.querySelectorAll('.edge').forEach((g) => g.classList.remove('on'));
    if (!focused) return;
    const on = (id, cls) => svg.querySelector(`.node[data-id="${CSS.escape(id)}"]`)?.classList.add(cls);
    on(focused, 'on');
    if (reach) {
      const r = reachOf(focused, reach);
      r.nodes.forEach((id) => id !== focused && on(id, 'rel'));
      r.edges.forEach((i) => svg.querySelector(`.edge[data-e="${i}"]`)?.classList.add('on'));
      return;
    }
    for (const e of edges) {
      if (e.from !== focused && e.to !== focused) continue;
      if (e.kind === 'copy' && offLinks.has('copy')) continue;
      svg.querySelector(`.edge[data-e="${e.i}"]`)?.classList.add('on');
      on(e.from === focused ? e.to : e.from, 'rel');
    }
  }
  function focus(id, dir = null) {
    focused = id && byId.has(id) ? id : null;
    reach = focused ? dir : null;
    mark();
    if (!host || host.hidden) return;
    ours = true;
    try {
      SC.showPanel(focused ? passport(byId.get(focused)) : overview(), bindPanel);
    } finally { ours = false; }
    shown = true;
    if (focused) svg?.querySelector(`.node[data-id="${CSS.escape(focused)}"]`)?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
  }

  // ---------- the details panel ----------
  const KIND_WORD = { channel: 'Entry', program: 'Program', job: 'Batch job', store: 'Data store', queue: 'Queue', copybook: 'Copybook', outside: 'Outside' };
  const EDGE_WORD = { starts: 'starts', control: 'hands control', dynamic: 'calls dynamically', reads: 'reads', writes: 'writes', uses: 'uses', messages: 'messages', same: 'is the same file as', unproven: 'may be the same file as', copy: 'is copied into' };
  const row = (id, note) => {
    const n = byId.get(id);
    return `<a class="row" data-zf="${h(id)}"><span class="dot" style="background:var(--accent)"></span><span class="rt"><div class="rn">${h(n.label)}</div><div class="rd">${h(note || KIND_WORD[n.type] || '')}</div></span></a>`;
  };
  function passport(n) {
    const ins = edges.filter((e) => e.to === n.id && e.kind !== 'copy');
    const outs = edges.filter((e) => e.from === n.id && e.kind !== 'copy');
    const copies = edges.filter((e) => e.kind === 'copy' && (e.from === n.id || e.to === n.id));
    const word = (e) => [EDGE_WORD[e.kind] || e.kind, e.label].filter(Boolean).join(' · ');
    const up = reachOf(n.id, 'up').nodes.size - 1, down = reachOf(n.id, 'down').nodes.size - 1;
    const notes = [...ins, ...outs].filter((e) => e.note).map((e) => `<p class="why">${h(e.note)}</p>`).join('');
    const chips = (n.chips || []).length ? `<div class="sec"><h3>Steps run <span class="c">${n.chips.length + (n.more || 0)}</span></h3><div class="list">${n.chips.map((c) => `<a class="row" data-zgo="${h(c.ref)}"><span class="rt"><div class="rn">${h(c.label)}</div><div class="rd">${h(c.calls.length ? 'calls ' + c.calls.join(', ') : 'program')}</div></span></a>`).join('')}</div></div>` : '';
    const members = (n.members || []).length ? `<div class="sec"><h3>In this group <span class="c">${n.members.length}</span></h3><div class="chips">${n.members.map((m) => `<span class="chip">${h(m)}</span>`).join('')}</div></div>` : '';
    const list = (title, es, end) => es.length ? `<div class="sec"><h3>${title} <span class="c">${es.length}</span></h3><div class="list">${es.map((e) => row(e[end], word(e))).join('')}</div></div>` : '';
    const copyRows = copies.length ? `<div class="sec"><h3>${n.type === 'copybook' ? 'Copied by' : 'Copybooks'} <span class="c">${copies.length}</span></h3><div class="list">${copies.map((e) => row(e.from === n.id ? e.to : e.from)).join('')}</div></div>` : '';
    return `<div class="zl-pass"><div class="sec"><div class="ph"><span class="kind">${h(KIND_WORD[n.type] || n.type)}${n.tag && n.tag !== KIND_WORD[n.type] ? ' · ' + h(n.tag) : ''}</span></div><h2 class="pt">${h(n.label)}</h2>${n.sub ? `<p class="pd">${h(n.sub)}</p>` : ''}${notes}
      <div class="acts"><button type="button" data-reach="up" aria-pressed="${reach === 'up'}">Upstream ${up}</button><button type="button" data-reach="down" aria-pressed="${reach === 'down'}">Downstream ${down}</button>${n.ref ? `<button type="button" data-zgo="${h(n.ref)}">Show it on the map</button>` : ''}<button type="button" data-zf="">Overview</button></div></div>
      ${chips}${members}${list('Comes from', ins, 'from')}${list('Goes to', outs, 'to')}${copyRows}</div>`;
  }
  function overview() {
    const c = A.counts || {}, f = D.facts || {}, p = f.programs || {};
    const inCount = nodes.filter((n) => n.type === 'store' && n.col === 0).length;
    const outCount = nodes.filter((n) => n.type === 'store' && n.col === 3).length;
    const stat = (v, t) => `<div><b>${fmt(v || 0)}</b><span>${h(t)}</span></div>`;
    const shared = (A.data || []).filter((d) => d.both);
    const unproven = edges.filter((e) => e.kind === 'unproven');
    const pick = (ref) => nodes.find((n) => n.ref === ref || n.id === ref);
    const item = (ref, label, note) => { const n = pick(ref); return n ? row(n.id, note) : `<a class="row" data-zgo="${h(ref)}"><span class="rt"><div class="rn">${h(label)}</div><div class="rd">${h(note)}</div></span></a>`; };
    let coupling = shared.length
      ? `<p class="pd">${shared.length === 1 ? 'One dataset or database is' : `${fmt(shared.length)} datasets and databases are`} used by both online and batch:</p><div class="list">${shared.slice(0, 6).map((d) => item(d.ref, d.label, 'online + batch')).join('')}</div>`
      : '<p class="pd">No dataset or database is proven to be shared by online and batch.</p>';
    if (unproven.length) coupling += unproven.map((e) => `<p class="why"><b>${h(byId.get(e.from).label)}</b> may be <b>${h(byId.get(e.to).label)}</b>. ${h(e.note || '')}</p>`).join('');
    const IFACE = { in: 'comes in', out: 'goes out', mq: 'MQ', transfer: 'file transfer' };
    const ifaces = (A.interfaces || []).slice(0, 8).map((x) => item(x.ref, x.label, IFACE[x.kind] || x.kind)).join('');
    const hot = (A.hot || []).slice(0, 5).map((x) => item(x.ref, x.label, `${fmt(x.loc)} lines${x.cc ? ` · CC ${x.cc}` : ''}`)).join('');
    const unplaced = (f.unplaced || []).length ? `<div class="sec"><h3>No job here <span class="c">${f.unplaced.length}</span></h3><p class="pd">No transaction, screen, message or job in this checkout starts ${h(f.unplaced.slice(0, 8).join(', '))}${f.unplaced.length > 8 ? ' …' : ''}. ${f.unplaced.length === 1 ? 'It sits' : 'They sit'} in the batch lane, tagged No job here.</p></div>` : '';
    return `<div class="zl-pass"><div class="sec"><div class="ph"><span class="kind">Architecture</span></div><h2 class="pt">At a glance</h2>
      <div class="stats">${stat(p.cics, 'CICS programs')}${stat(p.ims, 'IMS / MQ programs')}${stat(p.batch, 'batch programs')}${stat(c.jobs, 'jobs')}${stat(inCount, 'files come in')}${stat(outCount, 'go out')}</div>
      ${D.dense ? '<p class="why">This checkout is large: crowded lanes are grouped by part. Cards lists everything.</p>' : ''}</div>
      <div class="sec"><h3>Coupling</h3>${coupling}</div>
      ${ifaces ? `<div class="sec"><h3>Interfaces</h3><div class="list">${ifaces}</div></div>` : ''}
      ${hot ? `<div class="sec"><h3>Hot spots</h3><div class="list">${hot}</div></div>` : ''}${unplaced}
      <div class="sec"><h3>How to read it</h3><p class="pd">Lanes are where work runs; columns go from what starts it to what it keeps and sends out. Click a part to light up what it touches. Dashed rose: a link the scan cannot prove.</p></div></div>`;
  }
  function bindPanel(p) {
    p?.querySelectorAll('[data-zf]').forEach((a) => a.addEventListener('click', (ev) => { ev.preventDefault(); ev.stopPropagation(); focus(a.dataset.zf || null); }));
    p?.querySelectorAll('[data-reach]').forEach((b) => b.addEventListener('click', (ev) => { ev.stopPropagation(); focus(focused, reach === b.dataset.reach ? null : b.dataset.reach); }));
    p?.querySelectorAll('[data-zgo]').forEach((a) => a.addEventListener('click', (ev) => { ev.preventDefault(); ev.stopPropagation(); ctxRef.toMap?.(a.dataset.zgo); }));
  }

  // ---------- zoom, export ----------
  function applyScale() {
    if (!svg) return;
    svg.setAttribute('width', Math.round(W * scale));
    svg.setAttribute('height', Math.round(H * scale));
  }
  function fit() {
    const sc = el?.querySelector('.scroll');
    if (!sc || !W) return;
    scale = Math.max(0.35, Math.min(1.25, (sc.clientWidth - 8) / W));
    userZoom = false;
    applyScale();
  }
  function zoom(k) { scale = Math.max(0.25, Math.min(3, scale * k)); userZoom = true; applyScale(); }

  function fontFaces() {
    const out = [];
    for (const sheet of document.styleSheets) {
      let rules = [];
      try { rules = sheet.cssRules || []; } catch { continue; }
      for (const r of rules) if (r.type === CSSRule.FONT_FACE_RULE && /JetBrains Mono/i.test(r.style.getPropertyValue('font-family'))) out.push(r.cssText);
    }
    return out.join('\n');
  }
  function exportSvg() {
    const clone = svg.cloneNode(true);
    clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
    clone.setAttribute('width', W); clone.setAttribute('height', H);
    clone.querySelectorAll('.off').forEach((x) => x.remove());
    const st = document.createElementNS('http://www.w3.org/2000/svg', 'style');
    st.textContent = fontFaces() + DIA_CSS;
    clone.insertBefore(st, clone.firstChild);
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + new XMLSerializer().serializeToString(clone);
  }
  const fileBase = () => String(SC.graph.project?.name || 'map').replace(/[^\w.-]+/g, '_') + '-architecture';
  function download(href, name) {
    const a = document.createElement('a');
    a.href = href; a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
  }
  function exportPng() {
    const url = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(exportSvg());
    const img = new Image();
    img.onload = () => {
      const k = 2, c = document.createElement('canvas');
      c.width = W * k; c.height = H * k;
      const g = c.getContext('2d');
      g.scale(k, k); g.drawImage(img, 0, 0, W, H);
      try { download(c.toDataURL('image/png'), fileBase() + '.png'); } catch { SC.toast('This browser would not turn the diagram into a PNG; try Export SVG.'); }
    };
    img.onerror = () => SC.toast('This browser would not turn the diagram into a PNG; try Export SVG.');
    img.src = url;
  }

  // ---------- mount ----------
  function build() {
    el = document.createElement('div');
    el.id = 'zl-dia';
    el.className = 'zdv';
    el.innerHTML = `<div class="tools">
        <button type="button" data-act="style"></button><button type="button" data-act="theme"></button>
        <button type="button" data-act="out" title="Zoom out">−</button><button type="button" data-act="fit" title="Fit the width">Fit</button><button type="button" data-act="in" title="Zoom in">+</button>
        <span class="grow"></span>${D.dense ? '<span class="msg">Crowded lanes are grouped by part.</span>' : ''}
        <button type="button" data-act="svg">Export SVG</button><button type="button" data-act="png">Export PNG</button></div>
      <div class="scroll"><div class="wait">Laying out the diagram…</div></div>
      <div class="legend"><b>LEGEND</b>${TYPES.filter(([t]) => nodes.some((n) => n.type === t)).map(([t, l]) => `<button type="button" data-t="${t}"><i class="sw" style="border-color:var(--${TONE[t]});background:color-mix(in srgb, var(--${TONE[t]}) 18%, transparent)"></i>${h(l)}</button>`).join('')}
        <b style="margin-left:6px">LINKS</b>${LINKS.filter(([k]) => edges.some((e) => e.kind === k)).map(([k, l, c, st]) => `<button type="button" data-k="${k}"><i class="lk" style="border-top-color:${c};border-top-style:${st}"></i>${h(l)}</button>`).join('')}</div>`;
    const act = {
      style: () => { preset = preset === 'blueprint' ? 'classic' : 'blueprint'; set('zl-dia-preset', preset); applyLook(); },
      theme: () => { themePick = themePick === 'map' ? (theme() === 'dark' ? 'light' : 'dark') : themePick === 'light' ? 'dark' : 'map'; set('zl-dia-theme', themePick); applyLook(); },
      out: () => zoom(0.83), in: () => zoom(1.2), fit: () => fit(),
      svg: () => download('data:image/svg+xml;charset=utf-8,' + encodeURIComponent(exportSvg()), fileBase() + '.svg'),
      png: () => exportPng(),
    };
    el.querySelectorAll('[data-act]').forEach((b) => b.addEventListener('click', (ev) => { ev.stopPropagation(); act[b.dataset.act]?.(); }));
    el.querySelectorAll('.legend [data-t]').forEach((b) => b.addEventListener('click', () => { const t = b.dataset.t; offTypes.has(t) ? offTypes.delete(t) : offTypes.add(t); set('zl-dia-off-types', [...offTypes]); applyLegend(); }));
    el.querySelectorAll('.legend [data-k]').forEach((b) => b.addEventListener('click', () => { const k = b.dataset.k; offLinks.has(k) ? offLinks.delete(k) : offLinks.add(k); set('zl-dia-off-links', [...offLinks]); applyLegend(); mark(); }));
    applyLook();
    layout().then(() => {
      ports();
      const sc = el.querySelector('.scroll');
      sc.innerHTML = `<svg class="zd zdv" viewBox="0 0 ${W} ${H}" role="img" aria-label="${h('Architecture of ' + (SC.graph.project?.name || 'this checkout'))}"></svg>`;
      svg = sc.firstChild;
      svg.innerHTML = svgMarkup();
      svg.addEventListener('click', (ev) => {
        const g = ev.target.closest('.node');
        if (g) { ev.stopPropagation(); focus(focused === g.dataset.id && !reach ? null : g.dataset.id); return; }
        const e = ev.target.closest('.edge');
        if (e) { ev.stopPropagation(); const x = edges[+e.dataset.e]; focus(x.from); return; }
        focus(null);
      });
      svg.addEventListener('keydown', (ev) => { const g = ev.target.closest?.('.node'); if (g && (ev.key === 'Enter' || ev.key === ' ')) { ev.preventDefault(); focus(g.dataset.id); } });
      applyLook(); applyLegend(); fit(); mark();
      window.ZL_ARCH_DIAGRAM.ready = true;
      window.dispatchEvent(new CustomEvent('zl-dia-ready'));
    }).catch((err) => {
      console.error('lucille architect diagram', err);
      el.querySelector('.scroll').innerHTML = '<div class="wait">The diagram could not be laid out in this browser. Cards still list everything.</div>';
    });
  }
  window.addEventListener('resize', () => { if (host && !host.hidden && !userZoom) fit(); });
  // The map under the diagram can still re-render the panel (a shared link, a tour step): put ours back.
  SC.on('panel', () => {
    if (!host || host.hidden) return;
    if (!userZoom) requestAnimationFrame(fit);
    if (ours) return;
    shown = false;
    setTimeout(() => { if (!shown && host && !host.hidden) focus(focused, reach); }, 0);
  });
  document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape' && host && !host.hidden && focused) { focus(null); } });

  window.ZL_ARCH_DIAGRAM = {
    ready: false,
    /** Show the diagram in *where*; *ctx.toMap(ref)* leaves for the map at *ref*. */
    mount(where, ctx = {}) {
      ctxRef = ctx;
      host = where;
      if (!el) build();
      if (el.parentNode !== where) where.appendChild(el);
      host.hidden = false;
      requestAnimationFrame(() => { if (!userZoom) fit(); });
      focus(focused, reach);
    },
    unmount() { if (host) host.hidden = true; focused = null; reach = null; mark(); },
    focus: (id) => focus(id),
    /** Test and debugging hooks: positions after layout, and the SVG text an export writes. */
    nodes: () => nodes.map((n) => ({ id: n.id, x: n.x, y: n.y, w: n.w, h: n.h, lane: n.lane, col: n.col })),
    svgText: () => (svg ? exportSvg() : ''),
  };
})();
