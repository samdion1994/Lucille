// lucille: the Architect mode's big-picture board (graph.architect, from modes.py). Three lanes over the
// map: the online business areas, the datasets and databases the programs share (those both online and
// batch use first, with who writes and who reads them per side), and the batch schedules; then the
// interfaces (data that comes in from or goes out to other systems, MQ, file transfers) and the
// biggest programs, with their highest cyclomatic complexity. Picking a data or interface card
// lights up the areas, schedules and programs that use it and lists them in the details panel; an
// area, schedule or program opens on the map. Shown when the mode is Architect (10-modes.js); "Show
// the map" hides it and the Big picture button brings it back. When the build made a diagram
// (graph.architect.diagram), a Diagram | Cards switch in the heading shows it (16-architect-diagram.js)
// instead of these cards; Diagram is the default and each viewer's choice is kept in this browser.
// Talks to the viewer only through window.Floorplan.
(() => {
  const SC = window.Floorplan;
  const A = SC && SC.graph.architect;
  if (!A) return;
  const G = SC.graph;
  const { h, hk, fmt, plural } = SC;
  const files = new Map((G.files || []).map((f) => [f.p, f]));
  const flowsById = new Map([...(G.flows || []), ...(G.more_flows || [])].map((f) => [f.id, f]));

  const style = document.createElement('style');
  style.textContent = `
#zl-arch { position: absolute; z-index: 3; overflow: auto; display: grid; gap: 14px; align-content: start; padding: 4px 2px 24px; opacity: 0; transform: scale(0.985); transition: opacity 160ms ease, transform 180ms cubic-bezier(.22, 1, .36, 1); }
#zl-arch.is-open { opacity: 1; transform: scale(1); }
#zl-arch.is-closing { opacity: 0; transform: scale(0.985); pointer-events: none; }
#zl-arch[hidden] { display: none; }
html.zl-arch-on #svg, html.zl-arch-on #context, html.zl-arch-on #zoom { visibility: hidden; }
#zl-arch .ah { display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px 14px; }
#zl-arch .ah h2 { margin: 0; font-size: 22px; font-weight: 600; letter-spacing: -.01em; }
#zl-arch .ah p { margin: 0; color: var(--text-2); font-size: 13.5px; flex: 1 1 320px; }
#zl-arch .ah button { border: 0; border-radius: 8px; padding: 6px 12px; font: inherit; font-size: 12.5px; background: rgba(var(--ink), .07); color: var(--text); cursor: pointer; }
#zl-arch .lanes { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }
#zl-arch .lane { border: 1.5px dashed rgba(var(--ink), .16); border-radius: 14px; padding: 10px; display: grid; gap: 8px; align-content: start; min-width: 0; }
#zl-arch .lane > .lh { font-size: 11px; font-weight: 600; letter-spacing: .06em; text-transform: uppercase; color: var(--text-2); display: flex; justify-content: space-between; gap: 8px; }
#zl-arch .ac { text-align: left; border: 1px solid rgba(var(--ink), .1); border-radius: 10px; background: var(--menu-solid); padding: 9px 11px; font: inherit; color: var(--text); cursor: pointer; display: grid; gap: 3px; min-width: 0; transition: opacity .15s; }
#zl-arch .ac:hover { border-color: rgba(var(--ink), .28); }
#zl-arch .ac b { font-size: 13px; font-weight: 600; overflow-wrap: anywhere; }
#zl-arch .ac .s { font-size: 11.5px; color: var(--text-2); line-height: 1.35; overflow-wrap: anywhere; }
#zl-arch .ac .chips { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 3px; }
#zl-arch .chip { font-family: var(--mono); font-size: 10.5px; padding: 1px 6px; border-radius: 4px; background: rgba(var(--ink), .06); color: var(--text-2); }
#zl-arch .chip.both { color: var(--accent); }
#zl-arch .ac.on { outline: 2px solid var(--accent); }
#zl-arch .ac.rel { border-color: var(--accent); }
#zl-arch.picked .ac:not(.on):not(.rel) { opacity: .42; }
#zl-arch .hot { display: grid; grid-template-columns: repeat(auto-fill, minmax(190px, 1fr)); gap: 8px; }
#zl-arch .ac-wrap { position: relative; display: grid; min-width: 0; }
#zl-arch .ac-wrap > .ac { padding-right: 34px; }
#zl-arch .zl-arch-code-btn, .zl-arch-prow .zl-arch-code-btn { display: inline-flex; align-items: center; justify-content: center; width: 24px; height: 24px; padding: 0; border: 1px solid transparent; border-radius: 6px; background: transparent; color: var(--text-2); cursor: pointer; flex: none; }
#zl-arch .ac-wrap > .zl-arch-code-btn { position: absolute; top: 7px; right: 7px; z-index: 1; }
#zl-arch .zl-arch-code-btn:hover, .zl-arch-prow .zl-arch-code-btn:hover,
#zl-arch .zl-arch-code-btn:focus-visible, .zl-arch-prow .zl-arch-code-btn:focus-visible { color: var(--accent); background: rgba(var(--ink), .09); border-color: rgba(var(--ink), .16); }
#zl-arch .zl-arch-code-btn:focus-visible, .zl-arch-prow .zl-arch-code-btn:focus-visible { outline: 2px solid var(--ring, var(--accent)); outline-offset: 1px; }
#zl-arch .zl-arch-code-btn svg, .zl-arch-prow .zl-arch-code-btn svg { width: 13px; height: 13px; }
.zl-arch-prow { display: flex; align-items: center; gap: 4px; }
.zl-arch-prow > a.row { flex: 1 1 auto; min-width: 0; }
#zl-arch .more { font-size: 11.5px; color: var(--text-2); padding: 0 2px; }
#zl-arch .ah .seg { display: inline-flex; gap: 2px; padding: 3px; border-radius: 10px; background: rgba(var(--ink), .06); }
#zl-arch .ah .seg button { background: transparent; padding: 5px 10px; border-radius: 7px; color: var(--text-2); }
#zl-arch .ah .seg button[aria-pressed="true"] { background: var(--menu-solid); color: var(--text); box-shadow: 0 1px 2px rgba(0,0,0,.14); }
#zl-arch > .cards { display: grid; gap: 14px; align-content: start; }
@media (max-width: 760px) { #zl-arch .lanes { grid-template-columns: 1fr; } }
@media (prefers-reduced-motion: reduce) {
  #zl-arch, #zl-arch .ac { transition: none !important; animation: none !important; }
  #zl-arch, #zl-arch.is-open, #zl-arch.is-closing { transform: none !important; }
}
`;
  document.head.appendChild(style);

  function hasCodeViewer() {
    if (window.FLOORPLAN_FEATURES && typeof window.FLOORPLAN_FEATURES.codeViewer === 'boolean') {
      return window.FLOORPLAN_FEATURES.codeViewer;
    }
    return typeof window.ZL_OPEN_CODE === 'function';
  }
  const CODE_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>';
  const codeBtn = (ref, label, ctx) => {
    if (!hasCodeViewer() || !ref || !String(ref).startsWith('f:')) return '';
    const p = String(ref).slice(2);
    return `<button type="button" class="zl-arch-code-btn" data-arch-code="${hk(p)}" data-arch-label="${hk(label || p)}" data-arch-ctx="${hk(ctx || label || p)}" title="View source of ${hk(p)}" aria-label="View source of ${hk(label || p)}">${CODE_ICON}</button>`;
  };
  const bindArchCode = (root) => root?.querySelectorAll('[data-arch-code]').forEach((b) => b.addEventListener('click', (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    window.ZL_OPEN_CODE?.(b.dataset.archCode, { label: b.dataset.archLabel || '', context: b.dataset.archCtx || '', triggerEl: b });
  }));

  const stage = document.getElementById('stage');
  const board = document.createElement('div');
  board.id = 'zl-arch';
  board.hidden = true;
  stage?.appendChild(board);
  let picked = null;
  /** The diagram, when the build made one and 16-architect-diagram.js could start. */
  const DIA = () => ((A.diagram?.nodes || []).length ? window.ZL_ARCH_DIAGRAM || null : null);
  let view = 'diagram';
  try { view = SC.store.get('zl-arch-view', 'diagram') === 'cards' ? 'cards' : 'diagram'; } catch { /* the browser keeps nothing */ }

  const name = (ref) => { try { return SC.info(ref).name; } catch { return ref; } };
  const side = (list) => (list || []).length;
  const c = A.counts || {};
  const sideWords = (d) => {
    const wo = side(d.writers.online), wb = side(d.writers.batch);
    if (wo && wb) return 'Written online and in batch';
    if (wo) return 'Written online, read in batch';
    if (wb) return 'Written in batch, read online';
    return 'Read online and in batch';
  };
  /** The top-level part a member sits in (areas over 40 cards are split into nested boxes). */
  const areaOf = (ref) => { let x = ref, up; while ((up = SC.parentOf(x)) && up !== 'root') x = up; return x; };

  function render() {
    const online = A.online.map((a) => `<button class="ac" data-ref="${hk(a.ref)}"><b>${h(a.label)}</b><span class="s">${h(a.summary)}</span><span class="chips"><span class="chip">${fmt(a.loc)} lines</span><span class="chip">${plural(a.files, 'member')}</span></span></button>`).join('');
    const data = A.data.map((d, i) => `<button class="ac" data-d="${i}"><b>${h(d.label)}</b><span class="s">${d.both ? h(sideWords(d)) : h(d.summary.split('. ')[0])}</span><span class="chips">${d.both ? '<span class="chip both">online + batch</span>' : ''}<span class="chip">${side(d.writers.online) + side(d.writers.batch)} write</span><span class="chip">${d.users.length} use</span></span></button>`).join('');
    const batch = A.batch.map((b) => `<button class="ac" ${b.flow ? `data-flow="${h(b.flow)}"` : `data-ref="${hk(b.ref)}"`}><b>${h(b.label)}</b><span class="s">${h(b.flow ? (b.refs || []).map((r) => name(r)).join(' → ') : b.summary)}</span><span class="chips"><span class="chip">${plural(b.jobs, 'job')}</span></span></button>`).join('');
    const hot = A.hot.map((x) => {
      const btn = `<button class="ac" data-ref="${hk(x.ref)}"><b>${h(x.label)}</b><span class="s">${h(files.get(x.ref.slice(2))?.d || '')}</span><span class="chips"><span class="chip">${fmt(x.loc)} lines</span><span class="chip">${x.links} links</span>${x.cc ? `<span class="chip${x.cc > 50 ? ' both' : ''}" title="Highest cyclomatic complexity">CC ${x.cc}</span>` : ''}${x.sides.map((s) => `<span class="chip">${s}</span>`).join('')}</span></button>`;
      const cb = codeBtn(x.ref, x.label, `Hot spot · ${x.label}`);
      return cb ? `<div class="ac-wrap">${btn}${cb}</div>` : btn;
    }).join('');
    const IFACE = { in: 'Comes in', out: 'Goes out', mq: 'MQ', transfer: 'Transfer' };
    const ifaces = (A.interfaces || []).map((x, i) => `<button class="ac" data-i="${i}"><b>${h(x.label)}</b><span class="s">${h(x.kind === 'in' ? 'Read here, written by nothing in this repository' : x.kind === 'out' ? 'Written here, read by nothing in this repository' : x.summary)}</span><span class="chips"><span class="chip both">${IFACE[x.kind] || h(x.kind)}</span><span class="chip">${plural(x.users.length, 'member')}</span></span></button>`).join('');
    board.innerHTML = `<div class="ah"><h2>The big picture</h2><p>${plural(c.online_programs || 0, 'online program')} and ${plural(c.batch_programs || 0, 'batch program')} (${plural(c.jobs || 0, 'job')}); ${c.shared === 1 ? 'one dataset or database is' : `${fmt(c.shared || 0)} datasets and databases are`} used by both halves.</p>${DIA() ? '<div class="seg" role="group" aria-label="Big picture view"><button type="button" data-view="diagram">Diagram</button><button type="button" data-view="cards">Cards</button></div>' : ''}<button type="button" data-map>Show the map</button></div>
      <div class="cards"><div class="lanes">
        <div class="lane"><div class="lh"><span>Online</span><span>${A.online.length}</span></div>${online || '<div class="more">No online screens or transactions.</div>'}</div>
        <div class="lane"><div class="lh"><span>Shared data</span><span>${A.data.length}</span></div>${data || '<div class="more">No dataset or database is used by more than one program.</div>'}</div>
        <div class="lane"><div class="lh"><span>Batch${A.batch.some((b) => b.flow) ? ' · schedules' : ''}</span><span>${A.batch.length}</span></div>${batch || '<div class="more">No batch jobs.</div>'}</div>
      </div>
      ${ifaces ? `<div class="lane"><div class="lh"><span>Interfaces · what comes in and goes out</span><span>${A.interfaces.length}</span></div><div class="hot">${ifaces}</div></div>` : ''}
      ${hot ? `<div class="lane"><div class="lh"><span>Hot spots · the biggest programs</span></div><div class="hot">${hot}</div></div>` : ''}</div>
      <div class="dia-host" hidden></div>`;
    board.querySelector('[data-map]').onclick = () => hide();
    board.querySelectorAll('[data-ref]').forEach((b) => b.onclick = () => { hide(); SC.reveal(b.dataset.ref); });
    board.querySelectorAll('[data-flow]').forEach((b) => b.onclick = () => { hide(); SC.startFlow(b.dataset.flow); });
    board.querySelectorAll('[data-d]').forEach((b) => b.onclick = () => pick('d' + b.dataset.d));
    board.querySelectorAll('[data-i]').forEach((b) => b.onclick = () => pick('i' + b.dataset.i));
    board.querySelectorAll('[data-view]').forEach((b) => b.onclick = () => setView(b.dataset.view));
    bindArchCode(board);
    mark();
  }

  /** Diagram or Cards, as the switch says (Cards when there is no diagram). */
  function applyView() {
    const dia = DIA();
    const diagram = !!dia && view === 'diagram';
    board.classList.toggle('dia', diagram);
    board.querySelectorAll('[data-view]').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.view === view)));
    const host = board.querySelector('.dia-host');
    if (!dia || !host) return;
    if (diagram && !board.hidden) dia.mount(host, { toMap: (ref) => { hide(); SC.closePanel(); SC.reveal(ref); } });
    else dia.unmount();
  }
  function setView(next) {
    if (next === view) return;
    view = next;
    try { SC.store.set('zl-arch-view', view); } catch { /* the browser keeps nothing */ }
    picked = null;
    mark();
    SC.closePanel();
    applyView();
  }

  /** The picked card ('d3' = data card 3, 'i0' = interface card 0): its attribute and its entry. */
  const card = (key) => (key[0] === 'd' ? ['data-d', A.data[+key.slice(1)]] : ['data-i', (A.interfaces || [])[+key.slice(1)]]);
  /** Light up the areas, schedules and programs that use the picked data or interface card. */
  function mark() {
    board.classList.toggle('picked', picked != null);
    board.querySelectorAll('.ac').forEach((x) => x.classList.remove('on', 'rel'));
    if (picked == null) return;
    const [attr, d] = card(picked);
    const users = new Set(d.users);
    const areas = new Set(d.users.map(areaOf));
    board.querySelector(`[${attr}="${picked.slice(1)}"]`)?.classList.add('on');
    board.querySelectorAll('[data-ref]').forEach((x) => { if (areas.has(x.dataset.ref) || users.has(x.dataset.ref)) x.classList.add('rel'); });
    board.querySelectorAll('[data-flow]').forEach((x) => {
      const f = flowsById.get(x.dataset.flow);
      if (f && ((f.data || []).includes(d.ref) || f.steps.some((s) => users.has(s.ref)))) x.classList.add('rel');
    });
  }

  function rows(list, ctxLabel = '') {
    return (list || []).map((ref) => {
      const nm = name(ref);
      const row = `<a class="row" data-zgo="${hk(ref)}"><span class="dot" style="background:var(--accent)"></span><span class="rt"><div class="rn">${h(nm)}</div><div class="rd">${h(files.get(ref.slice(2))?.d || '')}</div></span></a>`;
      const cb = codeBtn(ref, nm, ctxLabel ? `${ctxLabel} · ${nm}` : nm);
      return cb ? `<div class="zl-arch-prow">${row}${cb}</div>` : row;
    }).join('');
  }
  function group(title, sides, ctxLabel = '') {
    const on = sides.online || [], ba = sides.batch || [];
    if (!on.length && !ba.length) return '';
    return `<div class="sec"><h3>${h(title)} <span class="c">${new Set([...on, ...ba]).size}</span></h3>${on.length ? `<div class="rd" style="margin:4px 0">Online</div><div class="list">${rows(on, `${ctxLabel} · ${title}`)}</div>` : ''}${ba.length ? `<div class="rd" style="margin:8px 0 4px">Batch</div><div class="list">${rows(ba, `${ctxLabel} · ${title}`)}</div>` : ''}</div>`;
  }
  const toMap = (el) => {
    el?.querySelectorAll('[data-zgo]').forEach((a) => a.addEventListener('click', (ev) => { ev.preventDefault(); ev.stopPropagation(); hide(); SC.closePanel(); SC.reveal(a.dataset.zgo); }));
    bindArchCode(el);
  };
  function pick(key) {
    picked = picked === key ? null : key;
    mark();
    if (picked == null) { SC.closePanel(); return; }
    const [attr, d] = card(key);
    if (attr === 'data-i') {
      const onMap = d.kind === 'in' || d.kind === 'out';
      SC.showPanel(`<div class="sec"><div class="ph"><span class="kind">Interface</span></div><h2 class="pt">${h(d.label)}</h2><p class="pd">${h(onMap ? `${d.summary}: ${d.kind === 'in' ? 'programs here read it, and nothing in this repository writes it, so it comes from another system or a manual load.' : 'programs here write it, and nothing in this repository reads it, so it goes to another system or a person.'}` : d.summary)}</p>
        ${onMap ? `<div class="list"><a class="row" data-zgo="${hk(d.ref)}"><span class="rt"><div class="rn">Show it on the map</div></span></a></div>` : ''}</div>
        <div class="sec"><h3>${d.kind === 'in' ? 'Read by' : d.kind === 'out' ? 'Written by' : 'Used by'} <span class="c">${d.users.length}</span></h3><div class="list">${rows(d.users, `Interface · ${d.label}`)}</div></div>`, toMap);
      return;
    }
    const others = d.users.filter((u) => ![...d.writers.online, ...d.writers.batch, ...d.readers.online, ...d.readers.batch].includes(u));
    SC.showPanel(`<div class="sec"><div class="ph"><span class="kind">Shared data</span></div><h2 class="pt">${h(d.label)}</h2><p class="pd">${h(d.summary)}</p>
      <div class="list"><a class="row" data-zgo="${hk(d.ref)}"><span class="rt"><div class="rn">Show it on the map</div></span></a></div></div>
      ${group('Writers', d.writers, d.label)}${group('Readers', d.readers, d.label)}
      ${others.length ? `<div class="sec"><h3>Also uses it <span class="c">${others.length}</span></h3><div class="list">${rows(others, d.label)}</div></div>` : ''}`, toMap);
  }

  function place() { // the map's free area, from just under the header (the board has its own heading)
    const a = SC.freeArea();
    const top = (document.querySelector('header')?.offsetHeight || 64) + 8;
    Object.assign(board.style, { left: a.x + 'px', top: top + 'px', width: a.w + 'px', height: Math.max(140, a.y + a.h - top) + 'px' });
  }
  let isShown = false;
  let hideTimer = null;
  let prevFocus = null;
  let archBtn = null;

  function show(triggerEl = null) {
    if (hideTimer !== null) { clearTimeout(hideTimer); hideTimer = null; }
    if (!isShown) prevFocus = triggerEl || document.activeElement || archBtn;
    isShown = true;
    if (!board.innerHTML) render();
    SC.stopFlow();
    document.documentElement.classList.add('zl-arch-on');
    board.classList.remove('is-closing');
    board.hidden = false;
    place();
    applyView();
    if (typeof requestAnimationFrame === 'function' && !window.ZL_UTIL?.prefersReducedMotion?.()) {
      requestAnimationFrame(() => { if (isShown) board.classList.add('is-open'); });
    } else {
      board.classList.add('is-open');
    }
  }
  function hide(restoreFocus = false) {
    if (hideTimer !== null) { clearTimeout(hideTimer); hideTimer = null; }
    const wasShown = isShown || !board.hidden;
    isShown = false;
    if (wasShown) DIA()?.unmount();
    document.documentElement.classList.remove('zl-arch-on');
    picked = null;
    mark();
    if (!board.hidden) {
      board.classList.remove('is-open');
      if (typeof requestAnimationFrame === 'function' && !window.ZL_UTIL?.prefersReducedMotion?.()) {
        board.classList.add('is-closing');
        hideTimer = setTimeout(() => {
          hideTimer = null;
          if (!isShown) {
            board.hidden = true;
            board.classList.remove('is-closing');
          }
        }, 180);
      } else {
        board.hidden = true;
        board.classList.remove('is-closing');
      }
    }
    const target = prevFocus || archBtn;
    prevFocus = null;
    if (restoreFocus && target && typeof target.focus === 'function' && target.isConnected !== false) {
      try { target.focus(); } catch { /* ignore focus errors */ }
    }
  }
  window.addEventListener('resize', () => { if (isShown && !board.hidden) place(); });
  SC.on('panel', () => { if (isShown && !board.hidden) requestAnimationFrame(place); });
  document.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Escape' || !isShown || ev.defaultPrevented) return;
    if (document.body?.classList?.contains('zl-shell-active')) return;
    if (document.querySelector('#modal.open, #palette.open, #ctxmenu:not([hidden]), #flowmenu.open, #legend.open, #ask-sheet:not([hidden]), #ask-warn.compact.expanded, #zl-cmd-palette:not([hidden]), #zl-shortcuts-modal:not([hidden]), #zl-sequence-modal:not([hidden]), #zl-code-drawer:not([hidden]), #zl-code-search:not([hidden]), #zl-para-tree-modal:not([hidden]), #zl-dataflow-modal:not([hidden]), #zl-field-impact-modal:not([hidden]), #zl-spec-modal:not([hidden])')) return;
    ev.preventDefault();
    ev.stopPropagation();
    hide(true);
  });

  archBtn = SC.addHeaderButton({ id: 'zl-arch-btn', label: 'Big picture', icon: 'home', title: 'Online, batch and the data they share, on one board', onClick: () => (isShown ? hide(true) : show(archBtn)) });
  const sync = () => (window.ZL_MODE && window.ZL_MODE() === 'architect' ? show() : hide());
  window.addEventListener('zl-mode', sync);
  SC.on('ready', sync);
})();
