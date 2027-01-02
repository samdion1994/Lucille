// ======================= inspector =======================
// ---------- editor links ----------
// "Open in editor": a link in an editor's own scheme, from the map's server (--editor), else architecture.json's
// "editor", else VS Code. {path} is the file's full path, {line} its line and {column} 1. Both were checked when they
// were set (editorTemplate in page-safety.mjs); they're checked again here, against the same list of schemes, so text
// in the page can never make this a script, data or web link.
const EDITOR_SCHEMES = ['vscode', 'vscode-insiders', 'vscodium', 'cursor', 'windsurf', 'zed', 'idea', 'phpstorm', 'pycharm', 'webstorm', 'goland', 'rubymine', 'clion', 'rider', 'txmt', 'mvim', 'subl'];
const LINK_BREAKERS = ['"', "'", '<', '>', '`', String.fromCharCode(92)];
const editorLink = (t) => typeof t === 'string' && t.length <= 300 && t.includes('{path}')
  && EDITOR_SCHEMES.includes((/^([a-z][a-z0-9+.-]*):/i.exec(t)?.[1] || '').toLowerCase())
  && ![...t].some((c) => c.charCodeAt(0) <= 32 || c.charCodeAt(0) === 127 || LINK_BREAKERS.includes(c)) ? t : null;
const EDITOR = editorLink(window.FLOORPLAN_SERVER?.editor) || editorLink(G.meta.editor) || 'vscode://file/{path}:{line}';
// a path as part of a link: encodeURI, plus the characters that would start a query, a fragment or another parameter
const linkPath = (s) => encodeURI(s).replace(/[#?&=+]/g, (c) => '%' + c.charCodeAt(0).toString(16).toUpperCase());
const editorUrl = (p, line = 1) => {
  if (!G.meta.root || PLAN) return null;
  try {
    const full = linkPath(G.meta.root.replace(/[\\]/g, '/').replace(/[/]+$/, '') + '/' + p);
    const at = { path: full, line: String(Math.max(1, Math.floor(Number(line)) || 1)), column: '1' };
    return EDITOR.replace(/[{](path|line|column)[}]/g, (_, k) => at[k]);
  } catch { return null; } // a path encodeURI can't take (a lone surrogate) gets no link
};
// ---------- end: editor links ----------
const rowFor = (item, extra = '', dotColor) => {
  const i = info(item);
  return `<a class="row" data-go="${hk(item)}" title="${h(i.path || '')}"><span class="dot" style="background:${dotColor || colorOf(i)}"></span><span class="rt"><div class="rn">${h(i.name)}</div>${i.desc ? `<div class="rd">${h(i.desc)}</div>` : ''}</span>${extra ? `<span class="rc">${extra}</span>` : ''}</a>`;
};
const routeRow = (ri, extra = '') => {
  const r = routes[ri];
  return `<a class="row" data-go="r:${ri}"><span class="method" style="--m:${methodVar(r.m)};margin-top:1px">${h(r.m)}</span><span class="rt"><div class="rn">${h(r.name)}</div>${r.d ? `<div class="rd">${h(r.d)}</div>` : ''}<div class="rp">${h(r.p)}</div></span>${extra ? `<span class="rc">${extra}</span>` : ''}</a>`;
};
const listSec = (title, rows, count, max = 30) => rows.length ? `<div class="sec"><h3>${h(title)} <span class="c">${count ?? rows.length}</span></h3><div class="list">${rows.slice(0, max).join('')}${rows.length > max ? `<div class="more">+${rows.length - max} more</div>` : ''}</div></div>` : '';
const pathBox = (p) => `<div class="pp"><span>${h(p)}</span><button data-copy="${hk(p)}" title="Copy">${iconI('copy')}</button></div>`;
function header(i) {
  const kind = i.type === 'node' ? i.kind : i.type === 'symbol' ? i.symKind : i.type === 'route' ? 'Endpoint' : (i.type === 'file' || i.type === 'module') ? fileKindLabel(i.f) : i.type;
  const desc = (i.type === 'file' || i.type === 'module') ? businessDesc(i.desc) : i.desc;
  return `<div class="ph"><span class="ico" style="--c:${colorOf(i)}">${icon(iconKey(i))}</span><span class="kindlabel">${h(kind)}</span></div>
    <h2 class="pt">${h(i.name)}</h2>${desc ? `<p class="pd">${h(desc)}</p>` : '<p class="pd empty">No description yet.</p>'}`;
}

function renderPanel() {
  const sel = state.selected;
  let html;
  if (sel && typeof sel === 'object' && sel.edge) html = edgePanel(state.edgeEls.get(sel.edge)?.e);
  else if (sel && sel.startsWith('x:')) html = itemPanel(connEntity(sel), true);
  else if (sel && sel.startsWith('m:')) html = itemPanel('f:' + sel.slice(2));
  else if (sel) html = itemPanel(sel);
  else html = state.container === 'root' ? overviewPanel() : state.container === 'q:answer' ? answerPanel() : itemPanel(state.container);
  // extensions add sections: 'overview' on the codebase panel, 'item' on a selected/opened item
  const where = sel && typeof sel === 'object' ? null : sel ? 'item' : state.container === 'root' ? 'overview' : state.container === 'q:answer' ? null : 'item';
  const target = sel && typeof sel === 'string' ? (sel.startsWith('x:') ? connEntity(sel) : sel.startsWith('m:') ? 'f:' + sel.slice(2) : sel) : state.container;
  const extOut = [];
  if (custom.panel) { html = custom.panel.html; extOut.push(...(custom.panel.bind ? [{ bind: custom.panel.bind, whole: true }] : [])); }
  else if (where) for (const fn of ext.sections[where]) {
    try {
      const r = fn(target);
      if (!r) continue;
      const o = typeof r === 'string' ? { html: r } : r;
      extOut.push(o);
      const block = `<div data-ext="${extOut.length - 1}">${o.html || ''}</div>`;
      // { top: true }: right after the panel's header section instead of at the end
      const second = o.top ? html.indexOf('<div class="sec"', 1) : -1;
      html = second > 0 ? html.slice(0, second) + block + html.slice(second) : html + block;
    } catch (e) { console.error('floorplan extension', e); }
  }
  panel.innerHTML = html || '';
  extOut.forEach((o, i) => { try { o.bind?.(o.whole ? panel : panel.querySelector(`[data-ext="${i}"]`)); } catch (e) { console.error('floorplan extension', e); } });
  panel.scrollTop = 0;
  panel.querySelectorAll('[data-go]').forEach((a) => a.addEventListener('click', (ev) => { ev.preventDefault(); reveal(a.dataset.go); }));
  panel.querySelectorAll('[data-open]').forEach((a) => a.addEventListener('click', (ev) => { ev.preventDefault(); open(a.dataset.open); }));
  panel.querySelectorAll('[data-flow]').forEach((a) => a.addEventListener('click', (ev) => { ev.preventDefault(); startFlow(a.dataset.flow); }));
  panel.querySelectorAll('[data-sel]').forEach((a) => a.addEventListener('click', (ev) => { ev.preventDefault(); select(a.dataset.sel); centerOn(a.dataset.sel); }));
  panel.querySelector('[data-goroot]')?.addEventListener('click', () => backToMap());
  panel.querySelectorAll('[data-copy]').forEach((a) => a.addEventListener('click', () => { copy(a.dataset.copy, { select: a.previousElementSibling }).then((ok) => { if (ok) a.textContent = '✓'; }); }));
  panel.querySelectorAll('a.row:not([href]):not([tabindex])').forEach((a) => {
    a.setAttribute('tabindex', '0');
    if (!a.hasAttribute('role')) a.setAttribute('role', 'button');
    a.addEventListener('keydown', (ev) => {
      if (ev.defaultPrevented) return;
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); ev.stopPropagation(); a.click(); }
    });
  });
  emit('panel', { selected: sel, container: state.container });
}

function answerPanel() {
  const a = state.answer;
  return `<div class="sec"><div class="ph"><span class="ico" style="--c:var(--accent)">${icon('feature')}</span><span class="kind">${h(a.kind || 'Answer')}</span></div><h2 class="pt">${h(a.title)}</h2><p class="pd">${h(a.question)}</p>${a.kind && a.answer ? `<div class="pd md">${md(a.answer)}</div>` : ''}
      <div class="actions"><button class="btn soft" data-goroot>Back to map</button></div></div>
    ${listSec('On this board', a.items.map((x, i) => { const ii = info(x.id); return `<a class="row" data-sel="${hk(x.id)}"><span class="anote" style="margin:0;padding:0;background:none;border:0"><b>${i + 1}</b></span><span class="rt"><div class="rn">${h(ii.name)}</div>${x.note ? `<div class="rd">${h(x.note)}</div>` : ''}${ii.path ? `<div class="rp">${h(ii.path)}</div>` : ''}</span></a>`; }))}
    ${a.steps?.length >= 2 ? `<div class="sec"><h3>Walkthrough <span class="c">${a.steps.length}</span></h3><div class="list">${a.steps.map((s, i) => `<a class="row" data-sel="${hk(s.id)}"><span class="dot" style="background:var(--accent)"></span><span class="rt"><div class="rn">${i + 1}. ${h(info(s.id).name)}</div><div class="rd">${h(s.note)}</div></span></a>`).join('')}</div></div>` : ''}`;
}

// Top-level parts, grouped under names people understand instead of bare colour dots.
const SYSTEM_GROUPS = [
  { label: 'Apps people use', hint: 'what users and staff open', kinds: ['ui'] },
  { label: 'Behind the scenes', hint: 'servers, background work, shared code', kinds: ['service', 'worker', 'library', 'feature', 'data', 'config'] },
  { label: 'Outside services', hint: 'other companies your app relies on', kinds: ['external'] },
  { label: 'Developer tools', hint: 'scripts, tests, deployment', kinds: ['script', 'test', 'infra'] },
];
const DEV_GROUPS = [
  { label: 'Code and definitions', hint: 'transactions, batch, programs, copybooks and definitions', kinds: ['ui', 'service', 'worker', 'library', 'feature', 'data', 'config'] },
  { label: 'Data and outside programs', hint: 'datasets, databases and system utilities', kinds: ['external'] },
  { label: 'Scripts and tools', hint: 'scripts, tests, deployment', kinds: ['script', 'test', 'infra'] },
];
function systemsSection(tops) {
  const placed = new Set();
  const activeGroups = technical() ? DEV_GROUPS : SYSTEM_GROUPS;
  const parts = activeGroups.map((g) => {
    const items = tops.filter((t) => g.kinds.includes(info(t).kind));
    items.forEach((t) => placed.add(t));
    return items.length ? `<div class="group-h">${h(g.label)}<span class="gd">${h(g.hint)}</span></div><div class="list">${items.map((t) => rowFor(t, info(t).kind === 'external' ? '' : technical() && !PLAN && statsOf(t)?.files ? fmt(statsOf(t).loc) + ' loc' : statsOf(t)?.files ? plural(statsOf(t).files, 'file') : '')).join('')}</div>` : '';
  });
  const rest = tops.filter((t) => !placed.has(t));
  if (rest.length) parts.push(`<div class="group-h">Other</div><div class="list">${rest.map((t) => rowFor(t)).join('')}</div>`);
  return `<div class="sec"><h3>Systems <span class="c">${tops.length}</span></h3>${parts.join('')}</div>`;
}

function overviewPanel() {
  const p = G.project;
  const tops = visibleKids('root');
  const areasCount = tops.filter((t) => t.startsWith('n:area.')).length;
  const undescribed = G.files.filter((f) => f.auto).length + routes.filter((r) => r.auto).length;
  return `<div class="sec"><div class="ph"><span class="ico" style="--c:var(--accent)">${icon('feature')}</span><span class="kind">${PLAN ? 'Blueprint' : 'Codebase'}</span></div><h2 class="pt">${h(p.name)}</h2>${p.summary ? `<p class="pd">${h(p.summary)}</p>` : ''}
      <div class="stats" style="margin-top:14px">${!technical() && !PLAN ? `<div><b>${fmt(areasCount || tops.length)}</b><span>areas</span></div><div><b>${fmt((G.flows || []).length)}</b><span>flows</span></div>` : `<div><b>${fmt(G.meta.counts.files)}</b><span>${PLAN ? 'planned files' : 'files'}</span></div>${PLAN ? `<div><b>${fmt((G.screens || []).length)}</b><span>screens</span></div>` : `<div><b>${fmt(G.meta.counts.loc)}</b><span>lines</span></div>`}`}<div><b>${fmt(routes.length)}</b><span>endpoints</span></div></div>
      ${undescribed ? `<div class="callout">${undescribed} files and endpoints still use generated names. Run the skill again to describe them.</div>` : ''}</div>
    ${systemsSection(tops)}
    ${listSec('Guided flows', G.flows.map((f) => `<a class="row" data-flow="${hk(f.id)}"><span class="dot" style="background:var(--accent)"></span><span class="rt"><div class="rn">${h(f.title)}</div>${f.description ? `<div class="rd">${h(f.description)}</div>` : ''}</span><span class="rc">${f.steps.length} steps</span></a>`))}
    ${technical() ? listSec('Repositories', G.meta.repos.map((r) => `<div class="row" style="cursor:default"><span class="dot" style="background:var(--text-4)"></span><span class="rt"><div class="rn">${h(r.name)}</div><div class="rp">${h(r.branch || '')} @ ${h((r.head || '').slice(0, 7))}</div></span></div>`)) : ''}
    ${technical() && p.entrypoints?.length ? listSec('Entrypoints', p.entrypoints.filter((e) => files.has(e)).map((e) => rowFor('f:' + e))) : ''}
    <div class="sec" style="color:var(--text-3);line-height:1.7;font-size:12px">Click a card to inspect it · double-click to open it<br><span class="kbd">/</span> search · <span class="kbd">⌫</span> up · <span class="kbd">F</span> fit · <span class="kbd">P</span> inspector</div>`;
}

function connections(item) {
  const own = new Set(chain(item));
  const inside = (x) => chain(x).includes(item);
  const peerOf = (x) => { const ch = chain(x); const idx = ch.findIndex((y) => own.has(y)); return ch[idx - 1] || x; };
  const out = new Map(), inn = new Map();
  for (const l of G.links) {
    const ia = inside(l.a), ib = inside(l.b);
    if (ia === ib) continue;
    const peer = peerOf(ia ? l.b : l.a);
    if (window.ZL_HIDDEN && window.ZL_HIDDEN(peer)) continue;
    const m = ia ? out : inn;
    const key = peer + '|' + l.k;
    const cur = m.get(key) || { peer, k: l.k, w: 0 };
    cur.w += l.w; m.set(key, cur);
  }
  for (const u of devresUsers.get(item) || []) {
    const key = u.a + '|' + u.l.k;
    const cur = inn.get(key) || { peer: u.a, k: u.l.k, w: 0 };
    cur.w += u.l.w; inn.set(key, cur);
  }
  const rows = (m) => [...m.values()].sort((a, b) => b.w - a.w).map((c) => rowFor(c.peer, `${KIND_LABEL[c.k]} · ${c.w}`, `var(--k-${c.k})`));
  return { out: rows(out), inn: rows(inn) };
}

function itemPanel(item, viaConnector) {
  const i = info(item);
  let html = `<div class="sec">${header(i)}`;
  const actions = [];
  if (drillable(item) && state.container !== item) actions.push(`<button class="btn soft" data-open="${hk(item)}">${iconI('drill')}Open</button>`);
  if (viaConnector || (parentOf.get(item) !== state.container && state.container !== item)) actions.push(`<button class="btn soft" data-go="${hk(item)}">Show on map</button>`);
  if (i.type === 'node' || i.type === 'dir') {
    const n = i.n, s = statsOf(item);
    if (n?.details) html += n.details.split(/\n\n+/).map((p) => `<p class="pd" style="margin-top:8px">${h(p)}</p>`).join('');
    if (technical() && (n?.paths?.length || i.d)) html += pathBox(i.d ? i.d.path + '/' : n.paths.join('  '));
    if (actions.length) html += `<div class="actions">${actions.join('')}</div>`;
    html += '</div>';
    if (s?.files) {
      const langs = Object.entries(n?.stats.langs || {}).sort((a, b) => b[1] - a[1]).slice(0, 5);
      const tot = langs.reduce((a, [, v]) => a + v, 0) || 1;
      const palette = ['#a78bfa', '#38bdf8', '#34d399', '#fbbf24', '#f472b6'];
      const nr = routes.filter((r) => chain('f:' + r.f).includes(item)).length;
      html += `<div class="sec"><div class="stats"><div><b>${fmt(s.files)}</b><span>${PLAN ? 'planned files' : technical() ? 'files' : 'components'}</span></div>${PLAN || !technical() ? '' : `<div><b>${fmt(s.loc)}</b><span>lines</span></div>`}<div><b>${nr}</b><span>endpoints</span></div></div>
        ${technical() && langs.length && !PLAN ? `<div class="bar">${langs.map(([, v], k) => `<span style="flex:${v};background:${palette[k]}"></span>`).join('')}</div><div class="legend-row">${langs.map(([l, v], k) => `<span><span class="dot" style="background:${palette[k]}"></span>${h(l)} ${Math.round((v / tot) * 100)}%</span>`).join('')}</div>` : ''}</div>`;
    }
    if (n?.packages?.length || n?.hosts?.length || n?.tags?.length) html += `<div class="sec"><h3>Matched by</h3><div class="tags">${[...n.packages.map((p) => 'pkg ' + p), ...n.hosts.map((p) => 'host ' + p), ...n.tags.map((t) => '#' + t)].map((t) => `<span class="tag">${h(t)}</span>`).join('')}</div></div>`;
    html += listSec('Inside', (kids.get(item) || []).filter((k) => !k.startsWith('f:')).map((k) => rowFor(k)));
    const c = connections(item);
    html += listSec('Used by', c.inn) + listSec('Depends on', c.out);
    if (n?.id?.startsWith('dr.')) {
      if (n.file && files.has(n.file)) html += listSec('Defined in', [rowFor('f:' + n.file)]);
      const progs = new Set((devresUsers.get(item) || []).map((u) => u.a));
      if (progs.size) {
        const seenTitle = new Set();
        const flowRows = [];
        for (const fl of [...(G.flows || []), ...(G.more_flows || [])]) {
          if (!fl || !fl.id || seenTitle.has(fl.title)) continue;
          if ((fl.steps || []).some((st) => progs.has(st.ref))) {
            seenTitle.add(fl.title);
            flowRows.push(`<a class="row" data-flow="${hk(fl.id)}"><span class="dot" style="background:var(--accent)"></span><span class="rt"><div class="rn">${h(fl.title)}</div>${fl.description ? `<div class="rd">${h(fl.description)}</div>` : ''}</span><span class="rc">${(fl.steps || []).length} steps</span></a>`);
          }
        }
        html += listSec('Flows using this', flowRows);
      }
    }
    const fl = (i.d ? i.d.files : G.files.filter((f) => chain('f:' + f.p).includes(item))).slice().sort((a, b) => b.loc - a.loc);
    html += listSec(PLAN ? 'Planned files' : technical() ? 'Files' : 'Components', fl.map((f) => rowFor('f:' + f.p, PLAN ? '' : technical() ? fmt(f.loc) : businessRole(f))), fl.length, 25);
  } else if (i.type === 'file' || i.type === 'module') {
    const f = i.f, fid = 'f:' + f.p, url = editorUrl(f.p);
    if (f.note) html += `<div class="callout">${h(f.note)}</div>`;
    if (f.tooLarge) html += `<div class="callout">Too big for Floorplan to read, so what it uses, its endpoints and any secrets in it weren’t checked. Ask Claude or Codex to update the floorplan with a bigger file limit to include it.</div>`;
    if (technical()) html += pathBox(f.p);
    if (technical() && url) actions.push(`<a class="btn soft" href="${hk(url)}">${iconI('open')}Open in editor</a>`);
    if (actions.length) html += `<div class="actions">${actions.join('')}</div>`;
    const owner = nodes.get(f.n);
    const hidePeer = (id) => !technical() && window.ZL_HIDDEN && chain(id).some((x) => window.ZL_HIDDEN(x));
    const inL = G.links.filter((l) => l.b === fid && !hidePeer(l.a)), outL = G.links.filter((l) => l.a === fid && !hidePeer(l.b));
    html += `</div><div class="sec"><div class="stats">${PLAN || !technical() ? `<div><b>${fmt(outL.length)}</b><span>uses</span></div>` : `<div><b>${fmt(f.loc)}</b><span>lines</span></div>`}<div><b>${(routesByFile.get(f.p) || []).length}</b><span>endpoints</span></div><div><b>${technical() ? (f.s || []).length : fmt(inL.length)}</b><span>${technical() ? 'exports' : 'used by'}</span></div></div>
      ${owner ? `<div class="list" style="margin-top:12px">${rowFor('n:' + owner.id, 'module')}</div>` : ''}</div>`;
    html += listSec('Endpoints', (routesByFile.get(f.p) || []).map((ri) => routeRow(ri)), undefined, 60);
    const rowL = (l, other) => rowFor(other, l.calls?.length ? plural(l.calls.length, 'call') : KIND_LABEL[l.k], `var(--k-${l.k})`);
    html += listSec('Used by', inL.map((l) => rowL(l, l.a)));
    html += listSec('Depends on', outL.map((l) => rowL(l, l.b)));
    const handlers = new Set((routesByFile.get(f.p) || []).map((ri) => routes[ri].h));
    if (technical()) html += listSec('Exports', (f.s || []).map((s, k) => [s, k]).filter(([s]) => !handlers.has(s[0])).map(([s, k]) => `<a class="row" ${parentOf.has(`s:${f.p}#${k}`) ? `data-go="s:${hk(f.p)}#${k}"` : ''}><span class="dot" style="background:var(--n-symbol)"></span><span class="rt"><div class="rn" style="font-family:var(--mono);font-size:12px">${h(s[0])}</div>${s[4] ? `<div class="rd">${h(s[4])}</div>` : ''}</span><span class="rc">${h(s[1])} · L${s[2]}</span></a>`), undefined, 60);
  } else if (i.type === 'route') {
    const r = i.r, url = editorUrl(r.f, r.l);
    html += pathBox(`${r.m} ${r.p}`);
    if (url) actions.push(`<a class="btn soft" href="${hk(url)}">${iconI('open')}Open handler</a>`);
    html += `<div class="actions">${actions.join('')}</div></div>`;
    html += `<div class="sec"><h3>Handled by</h3><div class="list">${rowFor('f:' + r.f, r.h ? h(r.h) + '()' : '')}</div></div>`;
    const ri = routes.indexOf(r);
    const callers = new Map();
    for (const l of G.links) { const n = (l.calls || []).filter(([x]) => x === ri).length; if (n) callers.set(l.a, (callers.get(l.a) || 0) + n); }
    html += callers.size ? listSec('Called from', [...callers.entries()].map(([a, n]) => rowFor(a, plural(n, 'call'), 'var(--k-http)')))
      : `<div class="sec"><h3>Called from</h3><p class="pd empty">No call sites matched in the scanned code. It may be called by an external system, or through a URL built at runtime.</p></div>`;
  } else if (i.type === 'symbol') {
    const url = editorUrl(i.f.p, i.s[2]);
    html += pathBox(`${i.f.p}:${i.s[2]}`);
    if (url) actions.push(`<a class="btn soft" href="${hk(url)}">${iconI('open')}Open in editor</a>`);
    html += `<div class="actions">${actions.join('')}</div></div>`;
    html += `<div class="sec"><h3>Defined in</h3><div class="list">${rowFor('f:' + i.f.p)}</div></div>`;
    const users = G.links.filter((l) => l.b === 'f:' + i.f.p && (l.names || []).some((nm) => nm === i.s[0] || (nm === 'default' && i.s[3])));
    html += listSec('Imported by', users.map((l) => rowFor(l.a)));
  } else html += '</div>';
  return html;
}

function edgePanel(e) {
  if (!e) return '';
  const eps = endpointsOf(e);
  const names = [...new Set(e.links.flatMap((l) => l.names || []))];
  const desc = e.links.map((l) => l.desc).filter(Boolean);
  const ep = (id) => id.startsWith('x:') ? connEntity(id) : id;
  const pairs = e.links.filter((l) => l.a.startsWith('f:') || l.b.startsWith('f:'));
  return `<div class="sec"><div class="ph"><span class="ico" style="--c:var(--k-${e.k})">${icon(e.k === 'http' ? 'route' : 'feature')}</span><span class="kind">${KIND_LABEL[e.k]} connection</span></div>
      <h2 class="pt">${h(nameOf(e.a))} → ${h(nameOf(e.b))}</h2>
      <p class="pd">${desc.length ? h(desc.join(' ')) : `${plural(e.w, 'connection')}${eps.length ? ` across ${plural(eps.length, 'endpoint')}` : ''}${e.k === 'http' && eps.length ? ', matched from call sites to route definitions' : ''}.`}</p>
      <div class="actions"><button class="btn soft" data-go="${hk(ep(e.a))}">Go to source</button><button class="btn soft" data-go="${hk(ep(e.b))}">Go to target</button></div></div>
    ${listSec('Endpoints', eps.map((x) => routeRow(x.i, plural(x.n, 'call'))), eps.length, 40)}
    ${names.length && technical() ? `<div class="sec"><h3>Imported names <span class="c">${names.length}</span></h3><div class="tags">${names.slice(0, 60).map((x) => `<span class="tag">${h(x)}</span>`).join('')}</div></div>` : ''}
    ${listSec('Files involved', pairs.map((l) => { const a = l.a.startsWith('f:') ? files.get(l.a.slice(2)) : null, b = l.b.startsWith('f:') ? files.get(l.b.slice(2)) : null;
      return `<a class="row" data-go="${hk(l.a)}"><span class="dot" style="background:var(--k-${l.k})"></span><span class="rt"><div class="rn">${h(a ? a.name : nameOf(l.a))} → ${h(b ? b.name : nameOf(l.b))}</div><div class="rp">${h(a ? a.p : '')}</div></span><span class="rc">${l.w}</span></a>`; }), pairs.length, 40)}`;
}

// ======================= search (command palette) =======================
const index = [
  ...G.nodes.map((n) => ({ id: 'n:' + n.id, name: n.label, desc: n.summary || '', path: n.id, kind: n.kind, w: 4 })),
  ...G.files.map((f) => ({ id: 'f:' + f.p, name: f.name, desc: f.d || '', path: f.p, kind: 'file', w: 3 })),
  ...routes.map((r, i) => ({ id: 'r:' + i, name: r.name, desc: r.d || '', path: `${r.m} ${r.p}`, kind: 'route', w: 3 })),
  ...G.files.flatMap((f) => (f.s || []).map((s, i) => ({ id: `s:${f.p}#${i}`, name: s[0], desc: s[4] || '', path: f.p, kind: symIcon(s[1]), w: 1 }))).filter((x) => parentOf.has(x.id)),
];
const pal = $('#palette'), sInput = $('#search'), sRes = $('#results');
let sActive = 0, sItems = [];
function openPalette() { pal.classList.add('open'); sInput.value = ''; runSearch(); setTimeout(() => sInput.focus(), 0); }
function closePalette() { pal.classList.remove('open'); }
function runSearch() {
  const terms = sInput.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  let scored = [];
  if (!terms.length) scored = (kids.get('root') || []).map((id) => [1, index.find((x) => x.id === id)]).filter((x) => x[1]);
  else for (const it of index) {
    if (!technical() && (it.kind === 'function' || it.kind === 'class')) continue;
    const n = it.name.toLowerCase(), d = it.desc.toLowerCase(), p = it.path.toLowerCase();
    let s = 0;
    for (const t of terms) {
      const sc = n === t ? 30 : n.startsWith(t) ? 20 : n.includes(t) ? 12 : p.includes(t) ? 6 : d.includes(t) ? 4 : 0;
      if (!sc) { s = 0; break; }
      s += sc;
    }
    if (s) scored.push([s + it.w * 2 - n.length * 0.02, it]);
  }
  sItems = scored.sort((a, b) => b[0] - a[0]).slice(0, 40).map((x) => x[1]);
  sActive = 0;
  sRes.innerHTML = sItems.map((it, i) => {
    const ii = info(it.id);
    const ic = it.kind === 'route' ? `<span class="method" style="--m:${methodVar(ii.r.m)}">${h(ii.r.m)}</span>` : `<span class="ico" style="--c:${colorOf(ii)}">${icon(iconKey(ii))}</span>`;
    return `<div class="r${i === 0 ? ' active' : ''}" data-i="${i}">${ic}<span class="rt"><div class="rn">${h(it.name)}</div><div class="rd">${h(it.desc || it.path)}</div></span><span class="rk">${h(it.kind === 'route' ? ii.r.p : it.kind)}</span></div>`;
  }).join('') || '<div class="empty">No matches</div>';
  sRes.querySelectorAll('.r').forEach((r) => {
    r.addEventListener('mousedown', (ev) => { ev.preventDefault(); pick(+r.dataset.i); });
    r.addEventListener('mousemove', (ev) => {
      if (palMouseX < 0) { palMouseX = ev.clientX; palMouseY = ev.clientY; return; }
      if (Math.abs(ev.clientX - palMouseX) < 3 && Math.abs(ev.clientY - palMouseY) < 3) return;
      palMouseX = ev.clientX; palMouseY = ev.clientY;
      setActive(+r.dataset.i);
    });
  });
}
let palMouseX = -1, palMouseY = -1;
function setActive(i) { sActive = i; sRes.querySelectorAll('.r').forEach((r, k) => r.classList.toggle('active', k === i)); sRes.children[i]?.scrollIntoView({ block: 'nearest' }); }
function pick(i) { const it = sItems[i]; if (!it) return; closePalette(); reveal(it.id); }
sInput.addEventListener('input', runSearch);
sInput.addEventListener('keydown', (ev) => {
  if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') { ev.preventDefault(); palMouseX = -1; palMouseY = -1; setActive(clamp(sActive + (ev.key === 'ArrowDown' ? 1 : -1), 0, sItems.length - 1)); }
  else if (ev.key === 'Enter') pick(sActive);
  else if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); closePalette(); }
});
pal.addEventListener('keydown', (ev) => {
  if (!pal.classList.contains('open')) return;
  if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); closePalette(); return; }
  if (ev.key === 'Tab') {
    const focusables = [...pal.querySelectorAll('input:not([disabled]), button:not([disabled]), [tabindex]:not([tabindex="-1"])')].filter((el) => !el.hidden);
    if (!focusables.length) return;
    ev.preventDefault();
    const cur = focusables.indexOf(document.activeElement);
    const next = cur < 0 ? 0 : (cur + (ev.shiftKey ? -1 : 1) + focusables.length) % focusables.length;
    focusables[next]?.focus();
  }
});
pal.addEventListener('mousedown', (ev) => { if (ev.target === pal) closePalette(); });
$('#search-btn').onclick = openPalette;
