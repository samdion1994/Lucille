// lucille: the map's three modes, picked in the top bar. Analyst shows the business areas, journeys and
// data in plain names, and the business rules (20-rules.js); Developer shows members, technical
// detail, what each program calls, copies and reads or writes with its lines, its cyclomatic
// complexity (rules.py), and Health; Architect opens the big-picture board (15-architect.js).
// The mode the map was built with (graph.meta.mode, `lu floorplan build --mode`) opens first; each
// viewer's last choice is kept in this browser. Other extensions read window.ZL_MODE() and listen for
// the window event 'zl-mode'. Talks to the viewer through window.Floorplan and the ZL_* hooks page.py
// puts in it (technical detail, hidden top-level parts, the Ask bar's audience).
(() => {
  const SC = window.Floorplan;
  if (!SC) return;
  const G = SC.graph;
  const { h, hk } = SC;
  const MODES = [
    { id: 'analyst', label: 'Analyst', title: 'Business areas, journeys, screens and data in plain names' },
  ];
  const IDS = MODES.map((m) => m.id);
  // top-level parts that are code detail, left off the first screen outside Developer
  const DETAIL = new Set(['n:copybooks', 'n:ext.system', 'n:ext.missing']);
  const TECH_BUCKETS = new Set([
    'n:batch', 'n:online', 'n:programs', 'n:scripts',
    'n:copybooks', 'n:definitions',
    'n:other', 'n:ext.system', 'n:ext.missing',
  ]);
  const hasFunctionalAreas = (G.nodes || []).some((n) => n.id.startsWith('area.'));
  // the viewer's choice, per map, kept with the mode the map was built with: a rebuild with another
  // --mode opens in that one again
  const KEY = 'zl-mode:' + (G.project?.name || 'map');
  const built = IDS.includes(G.meta?.mode) ? G.meta.mode : 'analyst';
  let stored = null;
  try { stored = SC.store.get(KEY, null); } catch { /* the browser keeps nothing */ }
  let mode = stored && stored.built === built && IDS.includes(stored.mode) ? stored.mode : built;
  const isHidden = (id) => {
    if (mode === 'developer') {
      if (id === 'n:programs' && [...SC.nodes.keys()].some((k) => k.startsWith('lang.'))) return true;
      return hasFunctionalAreas && typeof id === 'string' && id.startsWith('n:area.');
    }
    if (mode === 'analyst' && hasFunctionalAreas) return TECH_BUCKETS.has(id);
    return DETAIL.has(id);
  };
  /** Whether *id* sits in a part this mode leaves out (the part itself or anything inside it). */
  const inDetail = (id) => { for (let x = id; x && x !== 'root'; x = SC.parentOf(x)) if (isHidden(x)) return true; return false; };

  window.ZL_MODE = () => mode;
  window.ZL_TECHNICAL = () => mode === 'developer';
  window.ZL_HIDDEN = isHidden;

  const style = document.createElement('style');
  style.textContent = `
#zl-modes { display: inline-flex; gap: 2px; padding: 3px; border-radius: 10px; background: rgba(var(--ink), .06); margin-right: 6px; }
#zl-modes button { border: 0; background: transparent; color: var(--text-2); font: inherit; font-size: 12.5px; font-weight: 500; padding: 5px 10px; border-radius: 7px; cursor: pointer; }
#zl-modes button:hover { color: var(--text); }
#zl-modes button[aria-pressed="true"] { background: var(--menu-solid); color: var(--text); box-shadow: 0 1px 2px rgba(0,0,0,.14); }
#zl-modes button:focus-visible { outline: 2px solid var(--ring); outline-offset: -2px; }
html.zl-analyst #btn-health, html.zl-analyst #btn-recent,
html.zl-developer #tour-btn,
html.zl-architect #tour-btn, html.zl-architect #btn-recent, html.zl-architect #btn-health { display: none !important; }
html.zl-developer { --k-import: var(--k-data); }
html:not(.zl-architect) #zl-arch-btn { display: none !important; }
html:not(.zl-analyst) #tour { display: none !important; }
.zl-code td, .zl-code th { padding: 4px 6px 4px 0; text-align: left; vertical-align: top; font-size: 12.5px; border-bottom: 1px solid rgba(var(--ink), .08); }
.zl-code th { font-weight: 500; color: var(--text-2); font-size: 11.5px; }
.zl-code { border-collapse: collapse; width: 100%; }
.zl-code .m, .zl-m { font-family: var(--mono); font-size: 12px; }
.zl-tree { font-family: var(--mono); font-size: 12px; line-height: 1.7; color: var(--text-2); white-space: pre; overflow-x: auto; margin: 0; }
.zl-tree a { color: var(--text); cursor: pointer; text-decoration: none; }
.zl-tree a:hover { text-decoration: underline; }
.zl-line-btn { border: 0; background: none; padding: 0 2px; border-radius: 4px; font-family: var(--mono); font-size: inherit; color: var(--accent, var(--frappe-lavender, #babbf1)); cursor: pointer; text-decoration: none; }
.zl-line-btn:hover { text-decoration: underline; background: rgba(var(--ink), .07); }
.zl-line-btn:focus-visible { outline: 2px solid var(--ring); outline-offset: 1px; }
`;
  document.head.appendChild(style);

  // ---------- the switch ----------
  const bar = document.createElement('div');
  bar.id = 'zl-modes';
  bar.setAttribute('role', 'group');
  bar.setAttribute('aria-label', 'Map mode');
  bar.innerHTML = MODES.map((m) => `<button type="button" data-mode="${m.id}" title="${h(m.title)}">${h(m.label)}</button>`).join('');
  bar.addEventListener('click', (ev) => {
    const b = ev.target.closest('[data-mode]');
    if (b) { ev.stopPropagation(); setMode(b.dataset.mode); }
  });
  const slot = document.getElementById('hdr-ext');
  if (slot && MODES.length > 1) slot.prepend(bar);

  const KINDS_OFF = { analyst: ['import'], developer: [], architect: ['import'] };
  /** The mode's links: copies off outside Developer; Developer unifies data into imports (in the data color). */
  function modeKinds() { for (const k of Object.keys(SC.state.kinds)) SC.state.kinds[k] = !KINDS_OFF[mode].includes(k); }
  function apply() {
    for (const id of IDS) document.documentElement.classList.toggle('zl-' + id, id === mode);
    bar.querySelectorAll('[data-mode]').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.mode === mode)));
  }
  function setMode(next) {
    if (!IDS.includes(next) || next === mode) return;
    mode = next;
    try { SC.store.set(KEY, { mode, built }); } catch { /* the browser keeps nothing */ }
    apply();
    modeKinds();
    if (inDetail(SC.state.container)) SC.go('root');
    window.dispatchEvent(new CustomEvent('zl-mode', { detail: mode }));
    SC.setTechnical(mode === 'developer'); // redraws the map and the panel with this mode's detail
  }
  apply();
  modeKinds();
  SC.on('ready', () => {
    if (mode === 'developer') SC.setTechnical(true);
    if (inDetail(SC.state.container)) SC.go('root');
  }); // a shared link into a hidden part
  // The first-visit tour is Analyst's (its button and card are hidden in the other modes). Left running out
  // of sight it would still move the map, replace the panel and swallow Esc and the arrow keys.
  const quietTour = () => { if (mode !== 'analyst' && window.FloorplanTour?.active()) window.FloorplanTour.end(); };
  SC.on('panel', quietTour);
  window.addEventListener('zl-mode', quietTour);

  // ---------- Developer: what a program calls, copies and reads or writes ----------
  function hasCodeViewer() {
    if (window.FLOORPLAN_FEATURES && typeof window.FLOORPLAN_FEATURES.codeViewer === 'boolean') {
      return window.FLOORPLAN_FEATURES.codeViewer;
    }
    return typeof window.ZL_OPEN_CODE === 'function';
  }
  const CODE = G.code || {};
  const files = new Map((G.files || []).map((f) => [f.p, f]));
  const lineLinks = (path, ls, ctx = '') => {
    if (!(ls || []).length) return '';
    if (!hasCodeViewer()) {
      return h(ls.length > 3 ? `${ls.slice(0, 3).join(', ')} +${ls.length - 3}` : ls.join(', '));
    }
    const btns = ls.slice(0, 3).map((ln) => `<button type="button" class="zl-line-btn" data-cv-path="${hk(path)}" data-cv-line="${hk(String(ln))}" data-cv-ctx="${hk(ctx ? `${ctx} · L${ln}` : `L${ln}`)}" title="View source at line ${hk(String(ln))}" aria-label="View source at line ${hk(String(ln))}">${h(String(ln))}</button>`);
    return btns.join(', ') + (ls.length > 3 ? ` +${ls.length - 3}` : '');
  };
  const KIND_WORD = { cics_file: 'CICS file', dataset: 'dataset', file: 'file', table: 'DB2 table', database: 'IMS database', ims_segment: 'IMS segment', cursor: 'cursor', dbd: 'IMS DBD' };
  const link = (name, target) => target && files.has(target) ? `<a data-go="f:${hk(target)}">${h(name)}</a>` : h(name);

  /** CALL and XCTL two levels down, then the copybooks: ASCII, like a developer would sketch it. */
  function tree(path) {
    const c = CODE[path] || {};
    const out = [`<a data-go="f:${hk(path)}">${h(files.get(path)?.name || path)}</a>`];
    const calls = (c.calls || []).filter((x) => x[2] !== path);
    calls.forEach((x, i) => {
      const last = i === calls.length - 1 && !(c.copies || []).length;
      const verb = x[3] || 'CALL';
      out.push(`${last ? '└─' : '├─'} ${h(verb)} ${link(x[0], x[2])}${x[1].length ? `  :${lineLinks(path, x[1], `${verb} ${x[0]}`)}` : ''}`);
      const deeper = ((CODE[x[2]] || {}).calls || []).filter((y) => y[2] !== x[2] && y[2] !== path).slice(0, 4);
      deeper.forEach((y, j) => out.push(`${last ? '   ' : '│  '}${j === deeper.length - 1 ? '└─' : '├─'} ${h(y[3] || 'CALL')} ${link(y[0], y[2])}`));
    });
    const copies = c.copies || [];
    if (copies.length) {
      const shown = copies.slice(0, 6).map((x) => link(x[0], x[2])).join(' ');
      out.push(`└─ COPY ${shown}${copies.length > 6 ? ` +${copies.length - 6}` : ''}`);
    }
    return out.join('\n');
  }

  SC.addPanelSection('item', (id) => {
    if (mode !== 'developer' || typeof id !== 'string' || !id.startsWith('f:')) return null;
    const path = id.slice(2);
    const c = CODE[path];
    if (!c) return null;
    let html = '';
    const cx = c.complexity;
    if (cx && cx.max) {
      const worstHtml = cx.worst
        ? (hasCodeViewer()
          ? `, in <button type="button" class="zl-line-btn" data-cv-path="${hk(path)}" data-cv-query="${hk(cx.worst)}" data-cv-ctx="${hk('Paragraph · ' + cx.worst)}" title="Find ${hk(cx.worst)} in source">${h(cx.worst)}</button>`
          : `, in <span class="zl-m">${h(cx.worst)}</span>`)
        : '';
      html += `<div class="sec"><h3>Complexity</h3><p class="pd" style="margin:0">Highest cyclomatic complexity <b>${h(cx.max)}</b>${worstHtml}; ${h(cx.total)} over ${SC.plural(cx.procedures || 0, 'paragraph')}.${cx.max > 50 ? ' Over 50 is hard to test and to change safely.' : cx.max > 20 ? ' Over 20 is worth splitting.' : ''}</p></div>`;
    }
    const mt = c.metrics;
    if (mt) {
      const risk = mt.risk == null ? '' : `Risk <b>${h(mt.risk)}</b> of 100 (${h(mt.level)})${(mt.reasons || []).length ? `: ${h(mt.reasons.join('; '))}` : ''}. `;
      const dead = mt.dead || mt.unused ? ` ${SC.plural(mt.dead, 'paragraph')} nothing reaches, ${SC.plural(mt.unused, 'field')} nothing names.` : '';
      html += `<div class="sec"><h3>Risk and reach</h3><p class="pd" style="margin:0">${risk}A change here reaches ${SC.plural(mt.programs, 'program')}, ${SC.plural(mt.jobs, 'job')} and ${SC.plural(mt.entries, 'entry point')}.${dead} Tests: ${h(String(mt.tests || 'none').replace('_', ' '))}. About ${h(Number(mt.tokens).toLocaleString())} tokens to read whole.</p></div>`;
    }
    if ((c.data || []).length) {
      html += `<div class="sec"><h3>Files and tables <span class="c">${c.data.length}</span></h3><table class="zl-code"><tr><th>Name</th><th>Access</th><th>Lines</th></tr>${
        c.data.map((d) => `<tr><td><span class="m">${h(d[0])}</span><div class="rd">${h(KIND_WORD[d[1]] || d[1].replace(/_/g, ' '))}</div></td><td>${h(d[2])}</td><td class="m">${lineLinks(path, d[3], `${d[0]} · ${d[2]}`)}</td></tr>`).join('')
      }</table></div>`;
    }
    if ((c.calls || []).length || (c.copies || []).length) {
      html += `<div class="sec"><h3>Calls and copybooks <span class="c">${(c.calls || []).length + (c.copies || []).length}</span></h3><pre class="zl-tree">${tree(path)}</pre></div>`;
    }
    return html ? {
      html,
      top: true,
      bind: (el) => {
        el?.querySelectorAll('[data-cv-path]').forEach((b) => {
          b.addEventListener('click', (ev) => {
            ev.preventDefault();
            ev.stopPropagation();
            const opts = { context: b.dataset.cvCtx || '', triggerEl: b };
            if (b.dataset.cvLine) opts.line = +b.dataset.cvLine;
            if (b.dataset.cvQuery) opts.query = b.dataset.cvQuery;
            window.ZL_OPEN_CODE?.(b.dataset.cvPath, opts);
          });
        });
      },
    } : null;
  });

  // ---------- the overview says which mode this is ----------
  const ABOUT = {
    analyst: 'Analyst mode: what people do on the screens, the batch work and the data, in plain names.',
    developer: 'Developer mode: members, what each program calls, copies and reads or writes, with line numbers, and Health.',
    architect: 'Architect mode: online and batch side by side, the data they share, and where the code is biggest.',
  };
  if (MODES.length > 1) {
    SC.addPanelSection('overview', () => ({ html: `<div class="sec"><p class="pd" style="margin:0">${h(ABOUT[mode])} Switch modes at the top.</p></div>`, top: true }));
  }
})();
