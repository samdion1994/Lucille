// lucille: Architect diagram sizing, multi-lane ELK layout, and edge routing.
(() => {
  'use strict';
  const M = window.ZL_ARCH_DIA;
  if (!M) return;
  const { nodes, byId, edges, lanes, groups, MONO } = M;

  // ---------- sizes ----------
  const canvas = typeof document.createElement === 'function' ? document.createElement('canvas') : null;
  const ctx = canvas && typeof canvas.getContext === 'function' ? canvas.getContext('2d') : null;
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
    M.layoutState.W = right + 40;
    M.layoutState.H = y - LANE_GAP + 12;
    M.layoutState.laid = { colX, laneBoxes, right };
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

  Object.assign(M, {
    COL_GAP,
    TOP,
    tw,
    fitText,
    compact,
    chipText,
    chipW,
    size,
    layout,
    stack,
    ports,
    route,
    rounded,
    copyPath,
  });
})();
