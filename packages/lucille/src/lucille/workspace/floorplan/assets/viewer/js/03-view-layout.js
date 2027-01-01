// ======================= view projection =======================
const state = { container: 'root', selected: null, kinds: Object.fromEntries(KINDS.map((k) => [k, true])), t: { x: 0, y: 0, k: 1 }, layout: null, flow: null, viewports: new Map(), userViewport: false, prevMap: null };

function project(item, ctx) {
  const ch = chain(item);
  for (const x of ch) { if (ctx.vis.has(x)) return { item: x }; if (x === ctx.container) return null; }
  if (ctx.cchain.has(item)) return null;
  const idx = ch.findIndex((x) => ctx.cchain.has(x));
  return { outside: ch[idx - 1] };
}
/** The visible export whose definition most closely precedes a line (the caller of an HTTP request). */
function enclosingSymbol(f, line) {
  let best = null;
  (f.s || []).forEach((s, i) => { if (s[2] <= line && (!best || s[2] > best.line)) best = { line: s[2], id: `s:${f.p}#${i}` }; });
  return best && parentOf.has(best.id) ? best.id : null;
}

/** An answer's ad-hoc board: just the cards Claude picked, and every connection among them. */
function buildAnswerView() {
  const visible = state.answer.items.map((x) => x.id);
  const vis = new Set(visible);
  const up = (x) => { for (const y of chain(x)) if (vis.has(y)) return y; return null; };
  // a file that isn't on the board but some of its endpoints/exports are: route to those instead
  const down = (x, names) => {
    if (!x.startsWith('f:')) return [];
    const inside = visible.filter((v) => v !== x && chain(v).includes(x));
    if (!names?.length) return inside;
    const f = files.get(x.slice(2));
    const byName = inside.filter((v) => v.startsWith('s:') && names.some((nm) => { const s = symOf(v).s; return nm === s[0] || (nm === 'default' && s[3]); }));
    return byName.length ? byName : inside;
  };
  const proj = (x, names) => { const u = up(x); return u ? [u] : down(x, names); };
  // one hidden hop: a screen that reaches a request through an API-client file that isn't on the board
  const importersOf = new Map();
  for (const l of G.links) if (l.k === 'import' && l.b.startsWith('f:')) { if (!importersOf.has(l.b)) importersOf.set(l.b, []); importersOf.get(l.b).push(l.a); }
  const viaHidden = (x) => [...new Set((importersOf.get(x) || []).map(up).filter(Boolean))];
  const agg = new Map();
  const effKind = (k) => (useTechTree && k === 'data') ? 'import' : k;
  const add = (a, b, l, w) => {
    const k = effKind(l.k);
    const key = `${a}>${b}>${k}`;
    let e = agg.get(key);
    if (!e) { e = { id: 'e' + agg.size, a, b, k, w: 0, links: [] }; agg.set(key, e); }
    e.w += w; if (!e.links.includes(l)) e.links.push(l);
  };
  for (const l of state.answer.edges || []) {
    if (vis.has(l.a) && vis.has(l.b)) add(l.a, l.b, l, l.w || 1);
  }
  for (const l of G.links) {
    if (!linkShown(l, effKind(l.k))) continue;
    let srcs = proj(l.a), dsts = proj(l.b, l.names);
    if (!srcs.length && l.k === 'http' && l.a.startsWith('f:') && dsts.length) srcs = viaHidden(l.a);
    if (l.calls?.length) {
      const rs = [...new Set(l.calls.map(([ri]) => ri))].filter((ri) => ri != null && vis.has('r:' + ri)).map((ri) => 'r:' + ri);
      if (rs.length) dsts = rs;
      const f = l.a.startsWith('f:') ? files.get(l.a.slice(2)) : null;
      const syms = f ? [...new Set(l.calls.map(([, line]) => enclosingSymbol(f, line)).filter((s) => s && vis.has(s)))] : [];
      if (syms.length) srcs = syms;
    }
    for (const s of srcs) for (const d of dsts) if (s !== d && !chain(d).includes(s) && !chain(s).includes(d)) add(s, d, l, l.calls?.length ? l.calls.length : l.w);
  }
  // show containment (a file and its endpoint both on the board) as a faint line
  const containsLink = { k: 'contains', w: 1, a: '', b: '' };
  for (const v of visible) { const p = chain(v).slice(1).find((y) => vis.has(y)); if (p) add(p, v, containsLink, 1); }
  return { container: 'q:answer', visible, connectors: [], edges: [...agg.values()], hidden: 0 };
}
const answerNote = (item) => {
  if (state.container !== 'q:answer' || !state.answer) return null;
  const i = state.answer.items.findIndex((x) => x.id === item);
  return i < 0 || !state.answer.items[i].note ? null : { n: i + 1, text: state.answer.items[i].note };
};

function buildView(container) {
  if (container === 'q:answer') return buildAnswerView();
  const isFile = container.startsWith('f:');
  let visible = visibleKids(container).slice();
  if (isFile) {
    const hasTxConn = G.links.some((l) => l.b === container && l.a !== container && chain(l.a).includes('n:online'));
    if (hasTxConn) visible = visible.filter((v) => !v.startsWith('r:'));
    visible.unshift('m:' + container.slice(2));
  }
  const ctx = { container, vis: new Set(visible), cchain: new Set(chain(container)) };
  const agg = new Map(), connectors = new Map();
  const effKind = (k) => (useTechTree && k === 'data') ? 'import' : k;
  const add = (a, b, l, w = l.w) => {
    const k = effKind(l.k);
    const key = `${a}>${b}>${k}`;
    let e = agg.get(key);
    if (!e) { e = { id: 'e' + agg.size, a, b, k, w: 0, links: [] }; agg.set(key, e); }
    e.w += w; if (!e.links.includes(l)) e.links.push(l);
  };
  const conn = (side, entity) => { const id = `x:${side}:${entity}`; if (!connectors.has(id)) connectors.set(id, { id, side, entity }); return id; };

  if (isFile) {
    const mid = 'm:' + container.slice(2);
    for (const v of visible) {
      if (v.startsWith('r:') && state.kinds.call) add(v, mid, { a: v, b: mid, k: 'call', w: 1 });
    }
  }
  if (useTechTree && container === 'root' && ctx.vis.has('n:screens_bms') && ctx.vis.has('n:online') && state.kinds.call) {
    add('n:screens_bms', 'n:online', { a: 'n:screens_bms', b: 'n:online', k: 'call', w: (G.screens || []).filter((s) => (s.tags || []).includes('BMS')).length || 1 });
  }
  if (container === 'n:ims_databases' || container === 'n:db2_databases') {
    for (const v of visible) {
      for (const u of devresUsers.get(v) || []) {
        if (linkShown(u.l, effKind(u.l.k))) add(conn('in', u.a), v, u.l, u.l.w);
      }
    }
  }
  for (const l of G.links) {
    if (!linkShown(l, effKind(l.k))) continue;
    if (isFile) {
      const fid = container, f = files.get(fid.slice(2));
      if (l.b === fid && l.a !== fid) {
        const pa = project(l.a, ctx); if (!pa?.outside || (window.ZL_HIDDEN && window.ZL_HIDDEN(pa.outside))) continue;
        const src = conn('in', pa.outside);
        if (l.calls?.length) { let hit = false; for (const [ri] of l.calls) if (ri != null && ctx.vis.has('r:' + ri)) { add(src, 'r:' + ri, l, 1); hit = true; } if (!hit) add(src, 'm:' + f.p, l); continue; }
        const targets = new Set();
        for (const nm of l.names || []) { const i = (f.s || []).findIndex((s) => nm === 'default' ? s[3] : s[0] === nm); if (i >= 0 && ctx.vis.has(`s:${f.p}#${i}`)) targets.add(`s:${f.p}#${i}`); }
        if (!targets.size) targets.add('m:' + f.p);
        for (const t of targets) add(src, t, l);
      } else if (l.a === fid && l.b !== fid) {
        const pb = project(l.b, ctx); if (!pb?.outside || (window.ZL_HIDDEN && window.ZL_HIDDEN(pb.outside))) continue;
        const dst = conn('out', pb.outside);
        if (l.calls?.length) { for (const [, line] of l.calls) add(enclosingSymbol(f, line) || 'm:' + f.p, dst, l, 1); continue; }
        add('m:' + f.p, dst, l);
      }
      continue;
    }
    const pa = project(l.a, ctx), pb = project(l.b, ctx);
    if (!pa || !pb) continue;
    if (pa.item && pb.item) { if (pa.item !== pb.item) add(pa.item, pb.item, l); }
    else if (pa.item && pb.outside) { if (!(window.ZL_HIDDEN && window.ZL_HIDDEN(pb.outside))) add(pa.item, conn('out', pb.outside), l); }
    else if (pa.outside && pb.item) { if (!(window.ZL_HIDDEN && window.ZL_HIDDEN(pa.outside))) add(conn('in', pa.outside), pb.item, l); }
  }
  const edges = [...agg.values()];
  let hidden = 0;
  if (isFile && visible.length > 22) {
    const used = new Set(edges.flatMap((e) => [e.a, e.b]));
    const keep = visible.filter((v) => v.startsWith('m:') || used.has(v));
    hidden = visible.length - keep.length;
    visible.length = 0; visible.push(...keep);
  }
  return { container, visible, connectors: [...connectors.values()], edges, hidden };
}

// ======================= cards =======================
// Cards carry only what you read at a glance: icon, name, description, one count. Paths, kinds and
// sizes live in the hover tooltip and the details panel.
// [width, min height]
const SIZES = { node: [300, 128], dir: [272, 110], file: [284, 110], module: [284, 110], route: [300, 128], symbol: [260, 100] };
const NOTE_H = 64;
const FOOT_H = 30;   // the footer row: size on the left, recent-work pill on the right
const TITLE2_H = 10; // a title that wraps onto a second line
const GUTTER = 28; // room around each card for its shadow, selection ring and hover lift (matches --gutter)
/** Footer pieces: the card's size (modules / files / endpoints) and its recent-work pill. Empty when neither applies. */
function cardFoot(item) {
  const i = info(item);
  let size = '';
  if (i.type === 'node' && i.n.kind !== 'external') { const sub = (kids.get(item) || []).filter((k) => k.startsWith('n:')).length; size = sub ? plural(sub, 'module') : plural(statsOf(item).files, 'file'); }
  else if (i.type === 'dir') size = plural(statsOf(item).files, 'file');
  else if (i.type === 'module') size = `${fileKindLabel(i.f)} · this file`;
  else if (i.type === 'file') { const nr = (routesByFile.get(i.f.p) || []).length; size = nr ? plural(nr, 'endpoint') : ''; const fl = fileKindLabel(i.f); size = size ? `${fl} · ${size}` : fl; }
  const rec = recentOf(item), inside = recentIn.get(item.startsWith('m:') ? 'f:' + item.slice(2) : item);
  const pill = rec ? `<span class="rw">${recentLabel(rec)}</span>` : inside ? `<span class="rw soft">${inside.length} changed</span>` : '';
  return size || pill ? `<div class="foot">${size ? `<span class="meta">${size}</span>` : '<span></span>'}${pill}</div>` : '';
}
/** Extra height a card needs beyond its base size: a footer, and a title long enough to wrap. */
function cardExtraH(item) {
  const i = info(item);
  const [w] = SIZES[i.type] || SIZES.file;
  const name = i.type === 'route' ? i.r.name : i.type === 'symbol' ? i.s[0] : i.name;
  const room = w - 36 - (i.type === 'route' ? 0 : 40); // padding, and the icon beside the title
  let extra = (cardFoot(item) ? FOOT_H : 0) + (textW(name, 15, 600) > room ? TITLE2_H : 0);
  const descText = i.type === 'node' ? i.n?.summary : (i.type === 'file' || i.type === 'module') ? i.f?.d : i.type === 'route' ? i.r?.d : i.type === 'symbol' ? i.desc : '';
  if (descText) {
    const baseLines = i.type === 'node' ? 3 : 2;
    const lines = Math.min(6, Math.ceil(textW(descText, 13, 400) / Math.max(120, w - 36)));
    if (lines > baseLines) extra += (lines - baseLines) * 19 + 6;
  }
  return extra;
}
function cardHTML(item) {
  const i = info(item);
  let head = '', title = '', desc = '', cls = i.type;
  const dsc = (t) => t ? `<div class="desc full">${h(t)}</div>` : `<div class="desc empty">No description yet</div>`;
  if (i.type === 'node') {
    const n = i.n;
    if (n.kind === 'external' && !isMappedDataset(n)) cls += ' external';
    head = `<span class="ico">${icon(iconKey(i))}</span><div class="title">${h(n.label)}</div>`;
    desc = dsc(n.summary, 3);
  } else if (i.type === 'dir') {
    head = `<span class="ico">${icon('dir')}</span><div class="title">${h(i.name)}</div>`;
    desc = dsc(i.d.files.slice().sort((a, b) => b.loc - a.loc).slice(0, 4).map((f) => f.name).join(', ') + (i.d.files.length > 4 ? ', …' : ''), 2);
  } else if (i.type === 'file' || i.type === 'module') {
    const f = i.f;
    if (f.note) cls += ' has-note';
    head = `<span class="ico">${icon(iconKey(i))}</span><div class="title">${h(f.name)}</div>`;
    const bd = businessDesc(f.d);
    desc = f.kind === 'bms' && bd ? `<div class="desc full">${h(bd)}</div>` : dsc(bd, 2);
  } else if (i.type === 'route') {
    const r = i.r;
    head = `<span class="method" style="--m:${methodVar(r.m)}">${h(r.m)}</span><span class="rpath">${h(r.p)}</span>`;
    title = `<div class="title">${h(r.name)}</div>`;
    desc = dsc(r.d, 2);
  } else if (i.type === 'symbol') {
    head = `<span class="ico">${icon(i.kind)}</span><div class="title mono">${h(i.s[0])}</div>`;
    desc = i.desc ? dsc(i.desc, 2) : '';
  }
  const note = answerNote(item);
  const noteHTML = note ? `<div class="anote"><b>${note.n}</b><span>${h(note.text)}</span></div>` : '';
  if (recentOf(item)) cls += ' recent';
  else if (recentIn.get(item.startsWith('m:') ? 'f:' + item.slice(2) : item)) cls += ' recent-in';
  return `<div class="card ${cls}" style="--c:${colorOf(i)}"><div class="head">${head}</div>${title}${desc}${noteHTML}${cardFoot(item)}</div>`;
}
function connectorHTML(c) {
  const i = info(c.entity);
  return `<div class="card connector" style="--c:${colorOf(i)}"><span class="ico">${icon(iconKey(i))}</span><span class="lbl">${h(i.name)}</span><span class="dir-ico">${icon(c.side === 'in' ? 'in' : 'out')}</span></div>`;
}
/** Hover tooltip for a card: what it is, where it lives, and what you can do with it. */
function cardTip(id) {
  if (id.startsWith('x:')) {
    const i = info(connEntity(id));
    return `<div class="tt">${id.startsWith('x:in') ? 'From' : 'To'} ${h(i.name)}</div>${i.desc ? `<div class="td">${h(i.desc)}</div>` : ''}<div class="th"><span><span class="kbd">2×click</span> go there</span><span><span class="kbd">right-click</span> more</span></div>`;
  }
  const i = info(id);
  const st = statsOf(id);
  const kind = i.type === 'node' ? i.kind : i.type === 'route' ? 'endpoint' : i.type === 'symbol' ? i.symKind : (i.type === 'file' || i.type === 'module') ? fileKindLabel(i.f) : i.type;
  const where = !technical() ? '' : i.type === 'node' ? (i.n.paths || []).join('\n') : i.type === 'route' ? `${i.f.p}${i.r.h ? ` · ${i.r.h}()` : ''}` : i.path || '';
  const size = !st?.files ? '' : PLAN ? (i.type === 'file' || i.type === 'module' ? 'planned' : plural(st.files, 'planned file')) : !technical() ? (i.type === 'file' || i.type === 'module' ? '' : plural(st.files, 'component')) : i.type === 'file' || i.type === 'module' ? `${fmt(st.loc)} lines` : `${plural(st.files, 'file')} · ${fmt(st.loc)} lines`;
  const hints = [drillable(id) && state.container !== id ? '<span><span class="kbd">2×click</span> open</span>' : '', '<span><span class="kbd">right-click</span> more</span>'].join('');
  return `<div class="tt">${h(i.name)}</div><div class="td"${(i.type === 'file' || i.type === 'module') ? '' : ' style="text-transform:capitalize"'}>${h(kind)}${size ? ` · ${size}` : ''}</div>${where ? `<div class="tp">${h(where)}</div>` : ''}${recentTip(id)}<div class="th">${hints}</div>`;
}
/** Hover lines for recent work: what changed on this card and how it serves the request, or what changed inside it. */
function recentTip(id) {
  if (!recentShown) return '';
  const key = id.startsWith('m:') ? 'f:' + id.slice(2) : id;
  const task = (t) => h(recentTasks[t]?.title || 'Recent work');
  const rec = recentBy.get(key);
  if (rec) return rec.map((x) => `<div class="trw"><div class="trh">${x.change === 'new' ? 'New' : 'Changed'} · ${task(x.task)}</div>${x.note ? `<div class="trn">${h(x.note)}</div>` : ''}</div>`).join('');
  const inside = recentIn.get(key);
  if (!inside) return '';
  const tasks = [...new Set(inside.flatMap((x) => recentBy.get(x).map((r) => r.task)))];
  const names = inside.slice(0, 3).map((x) => info(x).name);
  return `<div class="trw"><div class="trh">${inside.length} changed inside · ${tasks.map(task).join(', ')}</div><div class="trn">${h(names.join(', '))}${inside.length > 3 ? ` and ${inside.length - 3} more` : ''}</div></div>`;
}

// ======================= layout =======================
const measure = document.createElement('canvas').getContext('2d');
const textW = (s, px = 12, w = 500) => { measure.font = `${w} ${px}px Inter, system-ui, sans-serif`; return measure.measureText(s).width; };

async function layout(view) {
  const deg = new Map();
  const bump = (id) => deg.set(id, (deg.get(id) || 0) + 1);
  for (const e of view.edges) { bump(e.a); bump(e.b); }
  const children = [];
  for (const item of view.visible) {
    const [w, hh] = SIZES[info(item).type] || SIZES.file;
    const nd = item.startsWith('n:') ? nodes.get(item.slice(2)) : null;
    const isFirst = view.container === 'root' && item === 'n:area.start';
    const isLast = nd && (nd.kind === 'external' || (view.container === 'root' && nd.kind === 'data'));
    const layerConstraint = isFirst ? 'FIRST' : isLast ? 'LAST' : null;
    children.push({ id: item, width: w, height: Math.max(hh + cardExtraH(item) + (answerNote(item) ? NOTE_H : 0), (deg.get(item) || 0) * 7 + 28), ...(layerConstraint ? { layoutOptions: { 'elk.layered.layering.layerConstraint': layerConstraint } } : {}) });
  }
  for (const c of view.connectors) {
    children.push({ id: c.id, width: clamp(textW(info(c.entity).name, 13) + 84, 150, 320), height: Math.max(42, (deg.get(c.id) || 0) * 7 + 14),
      layoutOptions: { 'elk.layered.layering.layerConstraint': c.side === 'in' ? 'FIRST_SEPARATE' : 'LAST_SEPARATE' } });
  }
  return elk.layout({
    id: 'g', children,
    edges: view.edges.map((e) => ({ id: e.id, sources: [e.a], targets: [e.b] })),
    layoutOptions: {
      'elk.algorithm': 'layered', 'elk.direction': 'RIGHT', 'elk.edgeRouting': 'ORTHOGONAL',
      'elk.layered.spacing.nodeNodeBetweenLayers': '130', 'elk.spacing.nodeNode': '32',
      'elk.layered.spacing.edgeEdgeBetweenLayers': '8', 'elk.spacing.edgeEdge': '8', 'elk.layered.spacing.edgeNodeBetweenLayers': '24',
      'elk.layered.nodePlacement.strategy': 'NETWORK_SIMPLEX', 'elk.layered.considerModelOrder.strategy': 'NODES_AND_EDGES',
      'elk.layered.thoroughness': '12', 'elk.separateConnectedComponents': 'true', 'elk.spacing.componentComponent': '80',
      'elk.padding': '[top=40,left=40,bottom=40,right=40]',
    },
  });
}

// ======================= render =======================
function roundedPath(pts, r = 10) {
  let d = `M${pts[0].x},${pts[0].y}`;
  for (let i = 1; i < pts.length - 1; i++) {
    const a = pts[i - 1], b = pts[i], c = pts[i + 1];
    const d1 = Math.hypot(b.x - a.x, b.y - a.y), d2 = Math.hypot(c.x - b.x, c.y - b.y);
    const rr = Math.min(r, d1 / 2, d2 / 2);
    if (!rr) { d += `L${b.x},${b.y}`; continue; }
    const p1 = { x: b.x + ((a.x - b.x) * rr) / d1, y: b.y + ((a.y - b.y) * rr) / d1 };
    const p2 = { x: b.x + ((c.x - b.x) * rr) / d2, y: b.y + ((c.y - b.y) * rr) / d2 };
    d += `L${p1.x.toFixed(1)},${p1.y.toFixed(1)}Q${b.x},${b.y} ${p2.x.toFixed(1)},${p2.y.toFixed(1)}`;
  }
  const z = pts[pts.length - 1];
  return d + `L${z.x},${z.y}`;
}

let renderToken = 0;
async function render(opts = {}) {
  const token = ++renderToken;
  const view = buildView(state.container);
  const loading = setTimeout(() => $('#loading').classList.add('on'), 160);
  let res;
  try { res = await layout(view); }
  catch (e) { console.error(e); clearTimeout(loading); $('#loading').classList.remove('on'); $('#empty').hidden = false; $('#empty').textContent = 'Layout failed: ' + e.message; return; }
  clearTimeout(loading);
  $('#loading').classList.remove('on');
  if (token !== renderToken) return;
  state.view = view; state.layout = res;
  queueMicrotask(() => emit('render', { container: state.container, view }));
  draw(view, res);
  renderContext(); renderCrumbs(); renderLegend(view);
  $('#empty').hidden = view.visible.length > 0;
  $('#empty').textContent = view.visible.length ? '' : 'Nothing inside.';
  if (opts.keepTransform) applyTransform();
  else if (opts.restoreTransform) setT(opts.restoreTransform, Boolean(opts.animateRestore));
  else if (!opts.skipFit) fit(false);
  applySelection();
  if (opts.after) opts.after();
}

function draw(view, res) {
  vp.innerHTML = '';
  state.bounds = { x: 0, y: 0, w: res.width, h: res.height };
  const edgeById = new Map(view.edges.map((e) => [e.id, e]));
  // layers, bottom to top: traces, flow effects (walkthrough line + pulse), cards, port dots
  const gCols = el('g', { class: 'cols' }, vp);
  const gEdges = el('g', { class: 'edges' }, vp), gFx = el('g', {}, vp), gNodes = el('g', {}, vp), gPorts = el('g', { class: 'edges' }, vp);
  state.fxLayer = gFx;
  drawColumns(gCols, view, res);
  state.edgeEls = new Map(); state.chipEls = new Map();
  for (const re of res.edges || []) {
    const e = edgeById.get(re.id), s = re.sections?.[0];
    if (!s) continue;
    const pts = [s.startPoint, ...(s.bendPoints || []), s.endPoint];
    const d = roundedPath(pts, 14);
    const g = el('g', { class: `edge k-${e.k}`, style: `color:var(--k-${e.k})` }, gEdges);
    const width = 1.3 + Math.min(4, Math.log2(e.w + 1)) * 0.5;
    el('path', { class: 'trace', d, 'stroke-width': width.toFixed(2) }, g);
    el('path', { class: 'flow', d }, g);
    el('path', { class: 'hit', d }, g);
    const pg = el('g', { class: `edge k-${e.k}`, style: `color:var(--k-${e.k})` }, gPorts);
    el('circle', { class: 'port', cx: s.startPoint.x, cy: s.startPoint.y, r: 3.4 }, pg);
    el('circle', { class: 'port', cx: s.endPoint.x, cy: s.endPoint.y, r: 3.4 }, pg);
    g.addEventListener('mouseenter', (ev) => showTip(ev, edgeTip(e)));
    g.addEventListener('mousemove', moveTip);
    g.addEventListener('mouseleave', hideTip);
    g.addEventListener('click', (ev) => { ev.stopPropagation(); select({ edge: e.id }); });
    g.addEventListener('contextmenu', (ev) => { ev.preventDefault(); ev.stopPropagation(); hideTip(); openMenu(ev, edgeMenu(e)); });
    state.edgeEls.set(e.id, { g, pg, d, e });
  }
  // cards rise in left-to-right, a few ms apart
  const order = res.children.slice().sort((a, b) => a.x - b.x || a.y - b.y);
  const delay = new Map(order.map((c, i) => [c.id, Math.min(i * 18, 360)]));
  for (const c of res.children) {
    const g = el('g', { class: 'node', transform: `translate(${c.x},${c.y})`, tabindex: '0', role: 'button', 'aria-label': revealHidden(nameOf(c.id)) }, gNodes);
    g.dataset.id = c.id;
    const fo = el('foreignObject', { x: -GUTTER, y: -GUTTER, width: c.width + GUTTER * 2, height: c.height + GUTTER * 2 }, g);
    fo.innerHTML = `<div class="fo-pad">${c.id.startsWith('x:') ? connectorHTML(view.connectors.find((x) => x.id === c.id)) : cardHTML(c.id)}</div>`;
    fo.querySelector('.card')?.style.setProperty('--d', `${delay.get(c.id)}ms`);
    g.addEventListener('click', (ev) => { ev.stopPropagation(); select(c.id); });
    g.addEventListener('dblclick', (ev) => { ev.stopPropagation(); if (ev.button !== 0) return; hideTip(); open(c.id); });
    g.addEventListener('keydown', (ev) => {
      if (ev.key === ' ') { ev.preventDefault(); ev.stopPropagation(); select(c.id); }
      else if (ev.key === 'Enter') { ev.preventDefault(); ev.stopPropagation(); open(c.id); }
    });
    g.addEventListener('contextmenu', (ev) => { ev.preventDefault(); ev.stopPropagation(); hideTip(); openMenu(ev, itemMenu(c.id)); });
    g.addEventListener('mouseenter', (ev) => tipSoon(ev, () => cardTip(c.id)));
    g.addEventListener('mousemove', moveTip);
    g.addEventListener('mouseleave', hideTip);
    state.chipEls.set(c.id, g);
  }
}

/** Brackets over the three columns of a view that has outside connections: what uses this part (left),
 *  what's inside it (middle), and what it uses (right). Drawn in map space so they pan and zoom with it. */
function drawColumns(g, view, res) {
  if (!view.connectors?.length || state.container === 'root' || state.container === 'q:answer') return;
  const span = (cs) => cs.length ? [Math.min(...cs.map((c) => c.x)), Math.max(...cs.map((c) => c.x + c.width))] : null;
  const ins = res.children.filter((c) => c.id.startsWith('x:in:'));
  const outs = res.children.filter((c) => c.id.startsWith('x:out:'));
  const mid = res.children.filter((c) => !c.id.startsWith('x:'));
  const y = Math.min(...res.children.map((c) => c.y)) - 26;
  const cols = [[span(ins), 'Used by'], [span(mid), `Inside ${info(state.container).name}`], [span(outs), 'Uses']];
  const placed = [];
  for (const [s, label] of cols) {
    if (!s) continue;
    const [x0, x1] = s, cx = (x0 + x1) / 2;
    const tw = textW(label, 13, 500) / 2 + 10;
    const half = Math.min(tw, (x1 - x0) / 2 - 12);
    const left = Math.min(x0, cx - tw), right = Math.max(x1, cx + tw);
    let rowY = y;
    while (placed.some((p) => p.y === rowY && !(right + 16 < p.left || left - 16 > p.right))) rowY -= 26;
    placed.push({ y: rowY, left, right });
    // ⌐—— label ——¬ : end ticks curl down toward the cards, with a gap in the line for the label
    el('path', { d: `M${x0},${rowY + 9} v-5 q0,-4 4,-4 H${cx - half} M${cx + half},${rowY} H${x1 - 4} q4,0 4,4 v5` }, g);
    el('text', { x: cx, y: rowY }, g).textContent = revealHidden(label);
  }
}
