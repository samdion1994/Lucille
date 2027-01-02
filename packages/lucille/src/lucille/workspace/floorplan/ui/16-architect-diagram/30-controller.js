// lucille: Architect diagram interactive controller — style/theme/legend/focus,
// passport & overview details panels, zoom, mount lifecycle, and ZL_ARCH_DIAGRAM API.
(() => {
  'use strict';
  const M = window.ZL_ARCH_DIA;
  if (!M) return;
  const { SC, A, D, h, fmt, nodes, byId, edges, TONE, TYPES, LINKS } = M;
  const U = window.ZL_UTIL || {};
  const cssEscape = typeof U.cssEscape === 'function'
    ? U.cssEscape
    : (val) => (typeof CSS !== 'undefined' && typeof CSS.escape === 'function'
      ? CSS.escape(String(val ?? ''))
      : String(val ?? '').replace(/["\\]/g, '\\$&'));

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
  if (typeof MutationObserver === 'function' && document.documentElement) {
    new MutationObserver(() => { if (themePick === 'map') applyLook(); }).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  }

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
    const on = (id, cls) => svg.querySelector(`.node[data-id="${cssEscape(id)}"]`)?.classList.add(cls);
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
    if (focused) svg?.querySelector(`.node[data-id="${cssEscape(focused)}"]`)?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
  }

  function hasCodeViewer() {
    if (window.FLOORPLAN_FEATURES && typeof window.FLOORPLAN_FEATURES.codeViewer === 'boolean') {
      return window.FLOORPLAN_FEATURES.codeViewer;
    }
    return typeof window.ZL_OPEN_CODE === 'function';
  }

  // ---------- the details panel ----------
  const KIND_WORD = { channel: 'Entry', program: 'Program', job: 'Batch job', store: 'Data store', queue: 'Queue', copybook: 'Copybook', outside: 'Outside' };
  const EDGE_WORD = { starts: 'starts', control: 'hands control', dynamic: 'calls dynamically', reads: 'reads', writes: 'writes', uses: 'uses', messages: 'messages', same: 'is the same file as', unproven: 'may be the same file as', copy: 'is copied into' };
  const row = (id, note) => {
    const n = byId.get(id);
    return `<a class="row" data-zf="${h(id)}"><span class="dot" style="background:var(--accent)"></span><span class="rt"><div class="rn">${h(n.label)}</div><div class="rd">${h(note || KIND_WORD[n.type] || '')}</div></span></a>`;
  };
  function passport(n) {
    const showCode = hasCodeViewer();
    const ins = edges.filter((e) => e.to === n.id && e.kind !== 'copy');
    const outs = edges.filter((e) => e.from === n.id && e.kind !== 'copy');
    const copies = edges.filter((e) => e.kind === 'copy' && (e.from === n.id || e.to === n.id));
    const word = (e) => [EDGE_WORD[e.kind] || e.kind, e.label].filter(Boolean).join(' · ');
    const up = reachOf(n.id, 'up').nodes.size - 1, down = reachOf(n.id, 'down').nodes.size - 1;
    const notes = [...ins, ...outs].filter((e) => e.note).map((e) => `<p class="why">${h(e.note)}</p>`).join('');
    const CODE_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>';
    const chips = (n.chips || []).length ? `<div class="sec"><h3>Steps run <span class="c">${n.chips.length + (n.more || 0)}</span></h3><div class="list">${n.chips.map((c) => {
      const base = `<a class="row" data-zgo="${h(c.ref)}"><span class="rt"><div class="rn">${h(c.label)}</div><div class="rd">${h(c.calls.length ? 'calls ' + c.calls.join(', ') : 'program')}</div></span></a>`;
      if (showCode && c.ref && String(c.ref).startsWith('f:')) {
        const p = String(c.ref).slice(2);
        return `<div class="step-row">${base}<button type="button" class="step-code-btn" data-zcode="${h(p)}" data-zlabel="${h(c.label)}" title="View source of ${h(p)}" aria-label="View source of ${h(c.label)}">${CODE_ICON}</button></div>`;
      }
      return base;
    }).join('')}</div></div>` : '';
    const members = (n.members || []).length ? `<div class="sec"><h3>In this group <span class="c">${n.members.length}</span></h3><div class="chips">${n.members.map((m) => `<span class="chip">${h(m)}</span>`).join('')}</div></div>` : '';
    const list = (title, es, end) => es.length ? `<div class="sec"><h3>${title} <span class="c">${es.length}</span></h3><div class="list">${es.map((e) => row(e[end], word(e))).join('')}</div></div>` : '';
    const copyRows = copies.length ? `<div class="sec"><h3>${n.type === 'copybook' ? 'Copied by' : 'Copybooks'} <span class="c">${copies.length}</span></h3><div class="list">${copies.map((e) => row(e.from === n.id ? e.to : e.from)).join('')}</div></div>` : '';
    const codeBtn = showCode && n.ref && String(n.ref).startsWith('f:') ? `<button type="button" data-zcode="${h(n.ref.slice(2))}" data-zlabel="${h(n.label)}">View source</button>` : '';
    return `<div class="zl-pass"><div class="sec"><div class="ph"><span class="kind">${h(KIND_WORD[n.type] || n.type)}${n.tag && n.tag !== KIND_WORD[n.type] ? ' · ' + h(n.tag) : ''}</span></div><h2 class="pt">${h(n.label)}</h2>${n.sub ? `<p class="pd">${h(n.sub)}</p>` : ''}${notes}
      <div class="acts"><button type="button" data-reach="up" aria-pressed="${reach === 'up'}">Upstream ${up}</button><button type="button" data-reach="down" aria-pressed="${reach === 'down'}">Downstream ${down}</button>${codeBtn}${n.ref ? `<button type="button" data-zgo="${h(n.ref)}">Show it on the map</button>` : ''}<button type="button" data-zf="">Overview</button></div></div>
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
    if (hasCodeViewer()) {
      p?.querySelectorAll('[data-zcode]').forEach((b) => b.addEventListener('click', (ev) => { ev.preventDefault(); ev.stopPropagation(); window.ZL_OPEN_CODE?.(b.dataset.zcode, { label: b.dataset.zlabel || '', triggerEl: b }); }));
    }
  }

  // ---------- zoom ----------
  function applyScale() {
    if (!svg) return;
    const { W, H } = M.layoutState;
    svg.setAttribute('width', Math.round(W * scale));
    svg.setAttribute('height', Math.round(H * scale));
  }
  function fit() {
    const sc = el?.querySelector('.scroll');
    const { W } = M.layoutState;
    if (!sc || !W) return;
    scale = Math.max(0.35, Math.min(1.25, (sc.clientWidth - 8) / W));
    userZoom = false;
    applyScale();
  }
  function zoomAt(k, clientX, clientY) {
    const sc = el?.querySelector('.scroll');
    const { W, H } = M.layoutState;
    const prevScale = scale;
    const nextScale = Math.max(0.25, Math.min(3, prevScale * k));
    if (!svg || !sc || !W || !H) {
      scale = nextScale;
      userZoom = true;
      applyScale();
      return;
    }
    if (nextScale === prevScale) return;
    const rect = typeof sc.getBoundingClientRect === 'function' ? sc.getBoundingClientRect() : null;
    const localX = rect && typeof clientX === 'number' ? clientX - rect.left : (sc.clientWidth || 0) / 2;
    const localY = rect && typeof clientY === 'number' ? clientY - rect.top : (sc.clientHeight || 0) / 2;
    const prevOffX = Math.max(0, ((sc.clientWidth || 0) - Math.round(W * prevScale)) / 2);
    const docX = (sc.scrollLeft + localX - prevOffX) / prevScale;
    const docY = (sc.scrollTop + localY) / prevScale;
    scale = nextScale;
    userZoom = true;
    applyScale();
    const newOffX = Math.max(0, ((sc.clientWidth || 0) - Math.round(W * nextScale)) / 2);
    sc.scrollLeft = Math.max(0, Math.round(docX * nextScale + newOffX - localX));
    sc.scrollTop = Math.max(0, Math.round(docY * nextScale - localY));
  }
  function zoom(k) { zoomAt(k); }

  // ---------- edge-click contract split & bidirectional sync ----------
  const G = SC.graph || {};
  const gFiles = G.files || [];
  const gCode = G.code || {};
  const gDatasets = G.datasets || [];
  const gDevres = G.devres || [];
  const gRoutes = G.routes || [];
  const cleanPath = (p) => String(p || '').replace(/^f:/, '').replace(/\\/g, '/').replace(/^\.?\//, '').trim();
  const stemOfPath = (p) => {
    const c = cleanPath(p);
    return c ? c.split('/').pop().replace(/\.[^.]+$/, '').toUpperCase() : '';
  };

  function findArchStoreSchema(n) {
    if (!n) return null;
    const rawNames = [
      n.label,
      String(n.id || '').replace(/^n:ext\.(datasets|db2|ims|cics)\./, ''),
    ].filter(Boolean).map((s) => String(s).trim().toUpperCase());
    for (const upper of rawNames) {
      for (const d of gDatasets) {
        if (!d || String(d.name || '').toUpperCase() !== upper) continue;
        const lay = (d.layouts || []).find((l) => l?.source?.path);
        if (lay?.source?.path) {
          return {
            path: cleanPath(lay.source.path),
            line: lay.source.line || 0,
            label: lay.source.member || lay.source.path.split('/').pop() || d.name,
          };
        }
      }
      const dot = upper.lastIndexOf('.');
      const seg = dot > 0 ? upper.slice(dot + 1) : upper;
      for (const dr of gDevres) {
        if (!dr) continue;
        const dn = String(dr.name || '').toUpperCase();
        if (dn === upper || dn === seg) {
          const p = dr.schema?.source || dr.file || '';
          if (p) return { path: cleanPath(p), line: 0, label: dr.name || p.split('/').pop() };
        }
      }
    }
    return null;
  }

  function resolveArchNodeFile(n) {
    if (!n) return null;
    if (n.ref && String(n.ref).startsWith('f:')) {
      const p = cleanPath(n.ref);
      if (p) return { path: p, line: 0, label: n.label || p.split('/').pop() };
    }
    if (n.type === 'job' && Array.isArray(n.chips)) {
      const chip = n.chips.find((c) => c?.ref && String(c.ref).startsWith('f:'));
      if (chip) {
        const p = cleanPath(chip.ref);
        return { path: p, line: 0, label: chip.label || n.label || p.split('/').pop() };
      }
    }
    if (n.type === 'store') {
      const sc = findArchStoreSchema(n);
      if (sc) return sc;
    }
    if (n.type === 'channel') {
      const want = String(n.label || String(n.id || '').replace(/^tran:/, '')).trim().toUpperCase();
      const rt = gRoutes.find((r) => r?.f && String(r.p || '').toUpperCase() === want);
      if (rt?.f) return { path: cleanPath(rt.f), line: 0, label: n.label || rt.p };
    }
    // Group node: match members or owning node id in G.files, preferring files present in G.code
    const memberSet = new Set((n.members || []).map((m) => String(m).toUpperCase()));
    const nodeRefId = n.ref && String(n.ref).startsWith('n:') ? String(n.ref).slice(2) : '';
    if (memberSet.size || nodeRefId) {
      let best = null;
      for (const f of gFiles) {
        if (!f?.p) continue;
        const fname = String(f.name || stemOfPath(f.p)).toUpperCase();
        const inMembers = memberSet.size && memberSet.has(fname);
        const inGroup = nodeRefId && (f.n === nodeRefId || (SC.chain && SC.chain('f:' + f.p).includes(n.ref)));
        if (!inMembers && !inGroup) continue;
        const score = (gCode[f.p] ? 100000 : 0) + (inMembers ? 10000 : 0) + (f.loc || 0);
        if (!best || score > best.score) best = { path: cleanPath(f.p), line: 0, label: f.name || f.p.split('/').pop(), score };
      }
      if (best) return { path: best.path, line: 0, label: best.label };
    }
    // Fallback: match node label against G.files stem
    const wantLbl = String(n.label || '').trim().toUpperCase();
    if (wantLbl) {
      let best = null;
      for (const f of gFiles) {
        if (!f?.p) continue;
        const fname = String(f.name || stemOfPath(f.p)).toUpperCase();
        if (fname !== wantLbl) continue;
        const score = (gCode[f.p] ? 100000 : 0) + (f.loc || 0);
        if (!best || score > best.score) best = { path: cleanPath(f.p), line: 0, label: f.name || f.p.split('/').pop(), score };
      }
      if (best) return { path: best.path, line: 0, label: best.label };
    }
    return null;
  }

  function mapArchEdgeKind(e, leftPath, rightPath, a, b) {
    if (e.kind === 'copy' || a?.type === 'copybook' || b?.type === 'copybook') return 'copy';
    if (e.kind === 'reads' || e.kind === 'writes' || e.kind === 'uses' || e.kind === 'same' || e.kind === 'unproven') return 'data';
    if (a?.type === 'job' || b?.type === 'job' || /\.(jcl|proc)$/i.test(leftPath || '') || /\.(jcl|proc)$/i.test(rightPath || '')) return 'jcl';
    return 'call';
  }

  function findPeerForStoreNode(storeNodeId, excludePath) {
    for (const other of edges) {
      if (other.from !== storeNodeId && other.to !== storeNodeId) continue;
      const peerId = other.from === storeNodeId ? other.to : other.from;
      const peer = byId.get(peerId);
      if (!peer || peer.type === 'store') continue;
      const res = resolveArchNodeFile(peer);
      if (res?.path && res.path !== excludePath) return res;
    }
    return null;
  }

  function resolveArchEdgeContract(e) {
    if (!e) return null;
    const a = byId.get(e.from);
    const b = byId.get(e.to);
    let left = resolveArchNodeFile(a);
    let right = resolveArchNodeFile(b);

    // If one side is a store without a DDL/copybook, pair with a job's program chip or another accessor of the store
    if (left && !right && b?.type === 'store') {
      const chip = a?.type === 'job' ? (a.chips || []).find((c) => c?.ref?.startsWith('f:') && cleanPath(c.ref) !== left.path) : null;
      if (chip) {
        right = { path: cleanPath(chip.ref), line: 0, label: chip.label };
      } else {
        right = findPeerForStoreNode(b.id, left.path);
      }
    } else if (!left && right && a?.type === 'store') {
      const chip = b?.type === 'job' ? (b.chips || []).find((c) => c?.ref?.startsWith('f:') && cleanPath(c.ref) !== right.path) : null;
      if (chip) {
        left = { path: cleanPath(chip.ref), line: 0, label: chip.label };
      } else {
        left = findPeerForStoreNode(a.id, right.path);
      }
    }
    if (!left?.path || !right?.path) return null;
    const kind = mapArchEdgeKind(e, left.path, right.path, a, b);
    const target = b?.type === 'store' ? b.label : (a?.type === 'store' ? a.label : (b?.label || a?.label || ''));
    return {
      leftPath: left.path,
      rightPath: right.path,
      leftLine: left.line || 0,
      rightLine: right.line || 0,
      leftLabel: left.label || a?.label || '',
      rightLabel: right.label || b?.label || '',
      kind,
      target,
      title: `${a?.label || left.label} → ${b?.label || right.label}`,
    };
  }

  let lastArchCodeSync = null;
  function archNodeMatchesSync(n, pathStr, targetStr, storeStr) {
    if (!n) return false;
    const clean = cleanPath(pathStr);
    const stem = stemOfPath(clean);
    const wantStore = String(storeStr || '').trim().toUpperCase();
    const wantTarget = String(targetStr || '').trim().toUpperCase();
    if (clean) {
      if (n.ref && cleanPath(n.ref) === clean) return true;
      if (Array.isArray(n.chips) && n.chips.some((c) => c?.ref && cleanPath(c.ref) === clean)) return true;
      if (n.ref && String(n.ref).startsWith('n:') && SC.chain && SC.chain('f:' + clean).includes(n.ref)) return true;
      if (stem && Array.isArray(n.members) && n.members.some((m) => String(m).toUpperCase() === stem)) return true;
    }
    const lbl = String(n.label || '').trim().toUpperCase();
    const nidTail = String(n.id || '').replace(/^(n:ext\.(datasets|db2|ims|cics)\.|tran:|f:)/, '').toUpperCase();
    for (const tok of [wantStore, wantTarget, stem]) {
      if (!tok) continue;
      if (lbl && (lbl === tok || lbl.endsWith('.' + tok) || tok.endsWith('.' + lbl))) return true;
      if (nidTail && (nidTail === tok || nidTail.endsWith('.' + tok))) return true;
    }
    return false;
  }

  function applyArchCodeSync(detail) {
    if (!svg) return;
    svg.querySelectorAll('.node.zl-sync-hi, .edge.zl-sync-hi').forEach((x) => x.classList.remove('zl-sync-hi'));
    if (!detail || !detail.active) return;
    const srcIds = new Set();
    const dstIds = new Set();
    for (const n of nodes) {
      if (detail.sourcePath && archNodeMatchesSync(n, detail.sourcePath, '', '')) srcIds.add(n.id);
      if ((detail.targetPath || detail.target || detail.storeName) && archNodeMatchesSync(n, detail.targetPath, detail.target, detail.storeName)) {
        dstIds.add(n.id);
      }
    }
    const allIds = new Set([...srcIds, ...dstIds]);
    for (const id of allIds) {
      svg.querySelector(`.node[data-id="${cssEscape(id)}"]`)?.classList.add('zl-sync-hi');
    }
    for (const e of edges) {
      const bothEnds = (srcIds.has(e.from) && dstIds.has(e.to)) || (dstIds.has(e.from) && srcIds.has(e.to));
      const labelHit = detail.target && e.label && String(e.label).toUpperCase() === String(detail.target).toUpperCase() && (srcIds.has(e.from) || srcIds.has(e.to));
      if (bothEnds || labelHit) {
        svg.querySelector(`.edge[data-e="${e.i}"]`)?.classList.add('zl-sync-hi');
      }
    }
  }

  function emitArchDiagramSync(detail) {
    if (typeof window.dispatchEvent !== 'function' || typeof CustomEvent !== 'function') return;
    window.dispatchEvent(new CustomEvent('zl-diagram-sync', { detail }));
  }

  let archCodeSyncBound = false;
  function ensureArchCodeSyncListener() {
    if (archCodeSyncBound || !hasCodeViewer() || typeof window.addEventListener !== 'function') return;
    archCodeSyncBound = true;
    window.addEventListener('zl-code-sync', (ev) => {
      if (!hasCodeViewer()) return;
      const detail = ev?.detail || null;
      lastArchCodeSync = detail && detail.active ? detail : null;
      applyArchCodeSync(lastArchCodeSync);
    });
  }
  ensureArchCodeSyncListener();

  // ---------- mount ----------
  function build() {
    ensureArchCodeSyncListener();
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
      svg: () => M.download('data:image/svg+xml;charset=utf-8,' + encodeURIComponent(M.exportSvg(svg)), M.fileBase() + '.svg'),
      png: () => M.exportPng(svg),
    };
    el.querySelectorAll('[data-act]').forEach((b) => b.addEventListener('click', (ev) => { ev.stopPropagation(); act[b.dataset.act]?.(); }));
    el.querySelectorAll('.legend [data-t]').forEach((b) => b.addEventListener('click', () => { const t = b.dataset.t; offTypes.has(t) ? offTypes.delete(t) : offTypes.add(t); set('zl-dia-off-types', [...offTypes]); applyLegend(); }));
    el.querySelectorAll('.legend [data-k]').forEach((b) => b.addEventListener('click', () => { const k = b.dataset.k; offLinks.has(k) ? offLinks.delete(k) : offLinks.add(k); set('zl-dia-off-links', [...offLinks]); applyLegend(); mark(); }));
    const scrollBox = el.querySelector('.scroll');
    if (scrollBox) {
      U.bindDragPan?.(scrollBox);
      scrollBox.addEventListener('wheel', (ev) => {
        if (!ev.ctrlKey && !ev.metaKey) return;
        ev.preventDefault();
        const factor = Math.max(0.75, Math.min(1.33, Math.exp(-ev.deltaY * 0.0022)));
        zoomAt(factor, ev.clientX, ev.clientY);
      }, { passive: false });
    }
    applyLook();
    M.layout().then(() => {
      M.ports();
      const { W, H } = M.layoutState;
      const sc = el.querySelector('.scroll');
      sc.innerHTML = `<svg id="arch-svg" class="zd zdv" viewBox="0 0 ${W} ${H}" role="img" aria-label="${h('Architecture of ' + (SC.graph.project?.name || 'this checkout'))}"></svg>`;
      svg = sc.firstChild;
      svg.innerHTML = M.svgMarkup(preset);
      const codeViewerOn = hasCodeViewer();
      const activateEdge = (edgeEl) => {
        const x = edges[+edgeEl.dataset.e];
        if (!x) return;
        if (hasCodeViewer()) {
          const contract = resolveArchEdgeContract(x);
          if (contract && typeof window.ZL_OPEN_CONTRACT === 'function') {
            window.ZL_OPEN_CONTRACT({ ...contract, triggerEl: edgeEl });
            return;
          }
        }
        focus(x.from);
      };
      svg.addEventListener('click', (ev) => {
        const g = ev.target.closest('.node');
        if (g) { ev.stopPropagation(); focus(focused === g.dataset.id && !reach ? null : g.dataset.id); return; }
        const e = ev.target.closest('.edge');
        if (e) {
          ev.stopPropagation();
          if (hasCodeViewer()) {
            activateEdge(e);
          } else {
            const x = edges[+e.dataset.e];
            if (x) focus(x.from);
          }
          return;
        }
        focus(null);
      });
      svg.addEventListener('keydown', (ev) => {
        if (ev.key !== 'Enter' && ev.key !== ' ') return;
        const g = ev.target.closest?.('.node');
        if (g) { ev.preventDefault(); focus(g.dataset.id); return; }
        if (hasCodeViewer()) {
          const e = ev.target.closest?.('.edge');
          if (e) { ev.preventDefault(); activateEdge(e); }
        }
      });
      if (codeViewerOn) {
        let hoveredArchEl = null;
        let archSyncEmitted = false;
        const clearArchHoverSync = () => {
          hoveredArchEl = null;
          if (archSyncEmitted) {
            archSyncEmitted = false;
            emitArchDiagramSync({ active: false });
          }
        };
        svg.addEventListener('mouseover', (ev) => {
          const targetEl = ev.target?.closest?.('.node, .edge');
          if (targetEl === hoveredArchEl) return;
          if (!hasCodeViewer() || !window.ZL_CODE_VIEWER?.isOpen?.()) {
            clearArchHoverSync();
            return;
          }
          if (!targetEl) {
            clearArchHoverSync();
            return;
          }
          hoveredArchEl = targetEl;
          if (targetEl.classList.contains('node')) {
            const n = byId.get(targetEl.dataset.id);
            if (!n) return;
            const resolved = resolveArchNodeFile(n);
            const kind = n.type === 'store' ? 'data' : n.type === 'copybook' ? 'copy' : n.type === 'job' ? 'jcl' : 'call';
            archSyncEmitted = true;
            emitArchDiagramSync({
              active: true,
              path: resolved?.path || '',
              target: n.label,
              storeName: n.type === 'store' ? n.label : '',
              kind,
            });
          } else if (targetEl.classList.contains('edge')) {
            const x = edges[+targetEl.dataset.e];
            if (!x) return;
            const a = byId.get(x.from);
            const b = byId.get(x.to);
            const contract = resolveArchEdgeContract(x);
            const stName = b?.type === 'store' ? b.label : (a?.type === 'store' ? a.label : '');
            archSyncEmitted = true;
            emitArchDiagramSync({
              active: true,
              fromPath: contract?.leftPath || resolveArchNodeFile(a)?.path || '',
              toPath: contract?.rightPath || resolveArchNodeFile(b)?.path || '',
              target: contract?.target || b?.label || '',
              storeName: stName,
              kind: contract?.kind || mapArchEdgeKind(x, '', '', a, b),
            });
          }
        });
        svg.addEventListener('mouseout', (ev) => {
          if (!hoveredArchEl) return;
          const rel = ev.relatedTarget;
          if (rel && hoveredArchEl.contains(rel)) return;
          clearArchHoverSync();
        });
      }
      applyLook(); applyLegend(); fit(); mark();
      if (codeViewerOn && lastArchCodeSync) applyArchCodeSync(lastArchCodeSync);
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
  document.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Escape' || !host || host.hidden || !focused) return;
    if (document.body?.classList?.contains('zl-shell-active')) return;
    if (document.querySelector('#modal.open, #palette.open, #ctxmenu:not([hidden]), #flowmenu.open, #legend.open, #ask-sheet:not([hidden]), #ask-warn.compact.expanded, #zl-cmd-palette:not([hidden]), #zl-shortcuts-modal:not([hidden]), #zl-sequence-modal:not([hidden]), #zl-code-drawer:not([hidden]), #zl-code-search:not([hidden]), #zl-para-tree-modal:not([hidden]), #zl-dataflow-modal:not([hidden]), #zl-field-impact-modal:not([hidden]), #zl-spec-modal:not([hidden])')) return;
    ev.preventDefault();
    ev.stopPropagation();
    ev.stopImmediatePropagation?.();
    focus(null);
  }, true);

  window.ZL_ARCH_DIAGRAM = {
    ready: false,
    /** Show the diagram in *where*; *ctx.toMap(ref)* leaves for the map at *ref*. */
    mount(where, ctx = {}) {
      ctxRef = ctx;
      host = where;
      if (!el) build();
      if (el.parentNode !== where) where.appendChild(el);
      host.hidden = false;
      if (typeof requestAnimationFrame === 'function' && !U.prefersReducedMotion?.()) {
        requestAnimationFrame(() => {
          if (host && !host.hidden) {
            el?.classList?.add('is-open');
            if (!userZoom) fit();
          }
        });
      } else {
        el?.classList?.add('is-open');
        if (!userZoom) fit();
      }
      focus(focused, reach);
    },
    unmount() {
      el?.classList?.remove('is-open');
      if (host) host.hidden = true;
      focused = null;
      reach = null;
      mark();
    },
    focus: (id) => focus(id),
    /** Test and debugging hooks: positions after layout, and the SVG text an export writes. */
    nodes: () => nodes.map((n) => ({ id: n.id, x: n.x, y: n.y, w: n.w, h: n.h, lane: n.lane, col: n.col })),
    svgText: () => (svg ? M.exportSvg(svg) : ''),
  };
})();
