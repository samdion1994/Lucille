// lucille: the Screens and Jobs menus, in place of floorplan's Screens menu (written for web pages).
// Screens lists every CICS screen by the heading on it, grouped by business area; picking one plays
// the journey to it from sign-on (graph.more_flows, `about` = its program), or shows what is behind
// it when no journey reaches it. Jobs lists every job by member with what its header comment says,
// and plays it step by step. A screen program's details add "Follow the journey", "See what is
// behind it" (the programs it CALLs or LINKs to and the data they use) and the screens it can go to
// next. graph.screens comes from screens.py.
(() => {
  const SC = window.Floorplan;
  if (!SC) return;
  const G = SC.graph;
  const { h, hk } = SC;
  const screens = (G.screens || []).filter((s) => s && s.file);
  const more = G.more_flows || [];
  const files = new Map((G.files || []).map((f) => [f.p, f]));
  const jobFlows = more.filter((f) => /^all\.job\./.test(f.id) && files.has(f.about));
  if (!screens.length && !jobFlows.length) return;

  const style = document.createElement('style');
  style.textContent = `
.zm { position: fixed; width: 360px; max-height: min(72vh, 600px); overflow: auto; transform-origin: top right; overscroll-behavior: contain; }
.zm .zm-f { position: sticky; top: -6px; margin: -6px -6px 4px; padding: 10px 10px 6px; background: var(--menu-solid); backdrop-filter: blur(20px); -webkit-backdrop-filter: blur(20px); z-index: 1; border-radius: 18px 18px 0 0; }
.zm .zm-f input { width: 100%; height: 34px; border: 0; border-radius: 12px; padding: 0 12px; background: rgba(var(--ink), .06); color: var(--text); outline: none; }
.zm .zm-g { padding: 10px 12px 4px; font-size: 12px; color: var(--text-3); }
.zm .zm-r { display: block; width: 100%; text-align: left; border: 0; background: none; color: var(--text); padding: 8px 12px; border-radius: 12px; cursor: pointer; }
.zm .zm-r:hover, .zm .zm-r.on { background: rgba(var(--ink), .07); }
.zm .zm-r b { font-weight: 500; display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.zm .zm-r .zm-top { display: flex; align-items: center; gap: 6px; justify-content: space-between; }
.zm .zm-r .zm-top b { flex: 1; min-width: 0; }
.zm .zm-tags { display: inline-flex; gap: 4px; flex-shrink: 0; }
.zm .zm-tag { font-size: 10px; font-weight: 600; letter-spacing: .03em; padding: 1px 6px; border-radius: 999px; background: rgba(var(--ink), .08); color: var(--text-2); }
.zm .zm-tag[data-t="CICS"] { background: rgba(56, 189, 248, .16); color: #0284c7; }
.zm .zm-tag[data-t="BMS"] { background: rgba(167, 139, 250, .16); color: #7c3aed; }
.zm .zm-tag[data-t="IMS"] { background: rgba(52, 211, 153, .16); color: #059669; }
.zm .zm-tag[data-t="MQ"] { background: rgba(251, 191, 36, .18); color: #b45309; }
.zm .zm-pills { display: flex; gap: 4px; flex-wrap: wrap; margin-top: 6px; }
.zm .zm-pill { border: 0; font: inherit; font-size: 11px; font-weight: 500; padding: 3px 8px; border-radius: 999px; background: rgba(var(--ink), .06); color: var(--text-2); cursor: pointer; }
.zm .zm-pill.on { background: var(--accent); color: #fff; }
.zm .zm-r span { font-size: 12px; color: var(--text-3); display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.zm .zm-none { padding: 14px 12px; color: var(--text-3); font-size: 12.5px; }
`;
  document.head.appendChild(style);

  const topLabel = new Map(G.nodes.filter((n) => !n.parent).map((n) => [n.id, n.label]));
  const areaName = (id) => topLabel.get(id) || 'Other transactions';
  const screenOf = new Map();
  for (const s of screens) if (!screenOf.has(s.file)) screenOf.set(s.file, s);

  function showBehind(s) {
    closeAll();
    const raw = (s.behind || []).filter((b) => SC.exists(b.id));
    // Order left-to-right: BMS screen -> transaction program -> called programs -> stored data
    const rank = { part: 0, screen: 1, server: 2, data: 3 };
    const items = raw.slice().sort((a, b) => (rank[a.kind] ?? 9) - (rank[b.kind] ?? 9));
    const steps = items.map((b) => ({ id: b.id, note: b.note }));
    const prog = items.find((b) => b.kind === 'screen');
    const edges = prog ? items.filter((b) => b.kind === 'part').map((b) => ({ a: b.id, b: prog.id, k: 'call', w: 1 })) : [];
    SC.showBoard({ kind: 'Transaction flow', icon: 'tx', title: s.name, question: `${s.url} — full flow from screen through programs to stored data`, items, steps, edges });
  }
  function playScreen(s) {
    closeAll();
    if (s.journey && more.some((f) => f.id === s.journey)) SC.startFlow(s.journey);
    else showBehind(s);
  }
  function playJob(f) { closeAll(); SC.startFlow(f.id); }

  // ---------- a header menu with a filter ----------
  const menus = [];
  function closeAll() { for (const m of menus) m.close(); }
  const isDev = () => window.ZL_MODE && window.ZL_MODE() === 'developer';
  function makeMenu({ id, label, icon, title, placeholder, groups, tags = [] }) {
    const el = document.createElement('div');
    el.id = id;
    el.className = 'menu glass zm';
    document.body.appendChild(el);
    let btn = null;
    let activeTag = '';
    function renderList(q = '') {
      const dev = isDev();
      const words = q.toLowerCase().split(/\s+/).filter(Boolean);
      const hit = (r) => (!dev || !activeTag || (r.tags || []).includes(activeTag)) && (!words.length || words.every((w) => r.find.includes(w)));
      let html = '', shown = 0;
      const all = [];
      for (const [group, rows] of groups()) {
        const kept = rows.filter(hit);
        if (!kept.length) continue;
        if (group) html += `<div class="zm-g">${h(group)}</div>`;
        for (const r of kept) {
          const badges = dev && (r.tags || []).length
            ? `<div class="zm-tags">${r.tags.map((t) => `<em class="zm-tag" data-t="${hk(t)}" style="font-style:normal">${h(t)}</em>`).join('')}</div>`
            : '';
          html += `<button class="zm-r" data-i="${all.length}"><div class="zm-top"><b>${h(r.name)}</b>${badges}</div>${r.sub ? `<span>${h(r.sub)}</span>` : ''}</button>`;
          all.push(r);
        }
        shown += kept.length;
      }
      if (!shown) html = `<div class="zm-none">Nothing matches “${h(q || activeTag)}”.</div>`;
      const list = el.querySelector('.zm-l');
      list.innerHTML = html;
      list.querySelectorAll('[data-i]').forEach((b) => b.onclick = (ev) => { ev.stopPropagation(); all[+b.dataset.i].go(); });
      list.querySelector('.zm-r')?.classList.add('on');
    }
    function open() {
      document.body.click();
      closeAll();
      activeTag = '';
      const pills = isDev() && tags.length
        ? `<div class="zm-pills"><button type="button" class="zm-pill on" data-tag="">All</button>${tags.map((t) => `<button type="button" class="zm-pill" data-tag="${hk(t)}">${h(t)}</button>`).join('')}</div>`
        : '';
      el.innerHTML = `<div class="zm-f"><input placeholder="${h(placeholder)}" spellcheck="false" autocomplete="off">${pills}</div><div class="zm-l"></div>`;
      renderList('');
      const input = el.querySelector('input');
      input.oninput = () => renderList(input.value);
      el.querySelectorAll('.zm-pill').forEach((p) => p.onclick = (ev) => {
        ev.stopPropagation();
        activeTag = p.dataset.tag || '';
        el.querySelectorAll('.zm-pill').forEach((x) => x.classList.toggle('on', x === p));
        renderList(input.value);
      });
      input.onkeydown = (ev) => {
        const rows = [...el.querySelectorAll('.zm-r')];
        const cur = rows.findIndex((r) => r.classList.contains('on'));
        if (ev.key === 'Enter' && rows[cur]) { ev.preventDefault(); rows[cur].click(); }
        else if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
          ev.preventDefault();
          const next = rows[Math.max(0, Math.min(rows.length - 1, cur + (ev.key === 'ArrowDown' ? 1 : -1)))];
          rows.forEach((r) => r.classList.toggle('on', r === next));
          next?.scrollIntoView({ block: 'nearest' });
        }
      };
      place();
      el.classList.add('open');
      input.focus();
    }
    function place() {
      const r = btn.getBoundingClientRect();
      const w = Math.min(360, innerWidth - 16);
      el.style.top = r.bottom + 8 + 'px';
      el.style.width = w + 'px';
      el.style.right = Math.min(Math.max(8, innerWidth - r.right), innerWidth - 8 - w) + 'px';
    }
    const isOpen = () => el.classList.contains('open');
    const menu = { open, close: () => el.classList.remove('open'), isOpen, el };
    menus.push(menu);
    btn = SC.addHeaderButton({ id: id + '-btn', label, icon, title, onClick: () => (isOpen() ? menu.close() : open()) });
    window.addEventListener('pointerdown', (ev) => { if (isOpen() && !el.contains(ev.target) && !btn.contains(ev.target)) menu.close(); }, true);
    window.addEventListener('keydown', (ev) => {
      if (!isOpen()) return;
      if (ev.key === 'Escape') { ev.stopImmediatePropagation(); ev.preventDefault(); menu.close(); btn?.focus?.(); }
      else if (ev.target?.tagName !== 'INPUT') ev.stopPropagation();
    }, true);
    window.addEventListener('resize', () => { if (isOpen()) place(); });
    return menu;
  }

  const fileName = (p) => files.get(p)?.name || p.split('/').pop();
  const isHiddenNode = (id) => !!(window.ZL_HIDDEN && window.ZL_HIDDEN('n:' + id));
  const hasBmsScreens = screens.some((s) => (s.tags || []).includes('BMS'));
  const cleanScreenName = (name) => String(name || '').replace(/\s*\([A-Z0-9]{2,8}\)\s*$/, '').trim() || name;
  let screenMenu = null;
  if (screens.length) {
    const presentTags = ['CICS', 'BMS', 'IMS', 'MQ'].filter((t) => screens.some((s) => (s.tags || []).includes(t)));
    screenMenu = makeMenu({
      id: 'zl-screens', label: 'Screens', icon: 'ui', placeholder: 'Find a screen or business area…',
      title: 'Pick a screen to follow the journey to it',
      tags: presentTags,
      groups: () => {
        const dev = isDev();
        const byArea = new Map();
        for (const s of screens) {
          const areaId = files.get(s.file)?.n || s.app;
          if (!dev) {
            if (isHiddenNode(areaId)) continue;
            if (hasBmsScreens && !(s.tags || []).includes('BMS')) continue;
          }
          if (!byArea.has(areaId)) byArea.set(areaId, []);
          byArea.get(areaId).push(s);
        }
        return [...byArea]
          .sort((a, b) => areaName(a[0]).localeCompare(areaName(b[0])))
          .map(([app, list]) => [byArea.size > 1 ? areaName(app) : '', list.map((s) => ({
            name: dev ? s.name : cleanScreenName(s.name),
            sub: dev
              ? `${s.url.replace(/^MAPSET /, 'Map ')} · ${fileName(s.file)}${s.journey ? '' : ' · no journey reaches it'}`
              : (s.description || `${areaName(app)} screen`),
            tags: s.tags || [],
            find: `${s.name} ${s.url} ${(s.tags || []).join(' ')} ${fileName(s.file)} ${areaName(app)} ${s.description || ''}`.toLowerCase(), go: () => playScreen(s),
          }))]);
      },
    });
  }
  let jobMenu = null;
  if (jobFlows.length) {
    jobMenu = makeMenu({
      id: 'zl-jobs', label: 'Batch', icon: 'worker', placeholder: 'Find a batch job or business process…',
      title: 'Pick a batch job to follow it step by step',
      groups: () => {
        const dev = isDev();
        const kept = dev ? jobFlows : jobFlows.filter((f) => {
          const areaId = files.get(f.about)?.n || '';
          return areaId && !isHiddenNode(areaId);
        });
        return [['', kept.map((f) => {
          const file = files.get(f.about);
          const what = (file?.d || '').replace(/^Job:\s*/, '');
          const words = f.steps.map((s) => s.note || '').join(' ');
          return { name: file?.name || f.title, sub: what, find: `${file?.name} ${f.about} ${what} ${words}`.toLowerCase(), go: () => playJob(f) };
        }).sort((a, b) => a.name.localeCompare(b.name))]];
      },
    });
  }

  // ---------- details panel ----------
  const dot = 'var(--n-ui)';
  SC.addPanelSection('item', (id) => {
    if (typeof id !== 'string' || !id.startsWith('f:')) return null;
    const path = id.slice(2);
    const s = screenOf.get(path);
    const job = jobFlows.find((f) => f.about === path);
    if (!s && !job) return null;
    let html = '<div class="sec"><h3>Follow it</h3><div class="list">';
    if (s?.journey) html += `<a class="row" data-z="journey"><span class="dot" style="background:${dot}"></span><span class="rt"><div class="rn">Follow the journey to this screen</div><div class="rd">From sign-on, one step at a time.</div></span></a>`;
    if (s) html += `<a class="row" data-z="behind"><span class="dot" style="background:${dot}"></span><span class="rt"><div class="rn">See what is behind it</div><div class="rd">The programs it calls or links to, and the data they read or change.</div></span></a>`;
    if (job) html += `<a class="row" data-z="job"><span class="dot" style="background:var(--n-worker)"></span><span class="rt"><div class="rn">Follow this job step by step</div><div class="rd">Each step, the program it runs and the datasets it uses.</div></span></a>`;
    html += '</div></div>';
    const next = s ? s.next || [] : [];
    if (next.length) html += `<div class="sec"><h3>Screens it can go to next <span class="c">${next.length}</span></h3><div class="list">${next.map((n, i) => `<a class="row" data-n="${i}"><span class="dot" style="background:${dot}"></span><span class="rt"><div class="rn">${h(n.name)}</div><div class="rp">${h(fileName(n.file))}${n.how === 'NEXT' ? ' · named as the next program' : ''}</div></span></a>`).join('')}</div></div>`;
    return {
      html,
      bind: (el) => {
        el?.querySelector('[data-z="journey"]')?.addEventListener('click', (ev) => { ev.preventDefault(); playScreen(s); });
        el?.querySelector('[data-z="behind"]')?.addEventListener('click', (ev) => { ev.preventDefault(); showBehind(s); });
        el?.querySelector('[data-z="job"]')?.addEventListener('click', (ev) => { ev.preventDefault(); playJob(job); });
        el?.querySelectorAll('[data-n]').forEach((a) => a.addEventListener('click', (ev) => { ev.preventDefault(); const n = next[+a.dataset.n]; SC.reveal('f:' + n.file); }));
      },
    };
  });
  SC.addPanelSection('overview', () => {
    const rows = [];
    if (screenMenu) rows.push(`<a class="row" data-o="screens"><span class="dot" style="background:${dot}"></span><span class="rt"><div class="rn">Start from a transaction</div><div class="rd">Pick one of the ${screens.length} transactions to follow the journey to it.</div></span></a>`);
    if (jobMenu) rows.push(`<a class="row" data-o="jobs"><span class="dot" style="background:var(--n-worker)"></span><span class="rt"><div class="rn">Start from batch</div><div class="rd">Pick one of the ${jobFlows.length} batch jobs to follow it step by step.</div></span></a>`);
    return {
      html: `<div class="sec"><h3>Where to start</h3><div class="list">${rows.join('')}</div></div>`,
      bind: (el) => {
        el?.querySelector('[data-o="screens"]')?.addEventListener('click', (ev) => { ev.preventDefault(); ev.stopPropagation(); screenMenu.open(); });
        el?.querySelector('[data-o="jobs"]')?.addEventListener('click', (ev) => { ev.preventDefault(); ev.stopPropagation(); jobMenu.open(); });
      },
    };
  });

  function openScreenFlow(item) {
    const s = screens.find((x) => (x.behind || []).some((b) => b.id === item) || ('f:' + x.file) === item);
    if (!s) return false;
    showBehind(s);
    return true;
  }

  // the tour names this menu on its last step
  window.FloorplanScreens = { list: screens, show: playScreen, openMenu: () => screenMenu?.open(), openScreenFlow };
})();
