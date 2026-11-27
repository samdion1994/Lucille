// lucille: the Analyst mode's business rules (graph.rules, from rules.py). A program, the screen it
// shows (its BMS map or its transaction) and a business area get a Rules section: what the code
// checks and works out, each as one plain sentence where the program says it itself (the message a
// validation shows), else as the condition or formula written in the code ("from the code"), with
// the paragraph and line it is on. An area lists its programs with the most rules first. Decisions
// are counted, not listed. The overview counts them for the whole map. Shown in Analyst mode only
// (10-modes.js). Talks to the viewer only through window.Floorplan.
(() => {
  const SC = window.Floorplan;
  const RULES = SC && SC.graph.rules;
  if (!RULES || !Object.keys(RULES).length) return;
  const G = SC.graph;
  const { h, hk, plural } = SC;
  const files = new Map((G.files || []).map((f) => [f.p, f]));
  const nodeParent = new Map((G.nodes || []).map((n) => [n.id, n.parent]));
  const SHOW = 12; // rules shown for one program before "Show all"
  const PER = 4; // rules shown per program in an area
  const PROGRAMS = 8; // programs shown in an area

  const style = document.createElement('style');
  style.textContent = `
.zl-rules { list-style: none; margin: 6px 0 0; padding: 0; display: grid; gap: 7px; }
.zl-rules li { display: grid; gap: 1px; font-size: 13px; line-height: 1.4; }
.zl-rules li .w { font-size: 11px; color: var(--text-3); }
.zl-rules li.code .t { font-family: var(--mono); font-size: 12px; color: var(--text-2); overflow-wrap: anywhere; }
.zl-rules li .k { display: inline-block; font-size: 10px; font-weight: 600; letter-spacing: .04em; text-transform: uppercase; color: var(--text-3); margin-right: 6px; }
.zl-rcount { font-size: 12px; color: var(--text-2); margin: 2px 0 0; }
.zl-rprog { margin-top: 12px; }
.zl-rprog > a { font-weight: 600; font-size: 13px; color: var(--text); cursor: pointer; text-decoration: none; }
.zl-rprog > a:hover { text-decoration: underline; }
.zl-rmore { border: 0; background: none; padding: 6px 0 0; font: inherit; font-size: 12.5px; color: var(--accent); cursor: pointer; }
`;
  document.head.appendChild(style);

  const analyst = () => !window.ZL_MODE || window.ZL_MODE() === 'analyst';
  // the programs behind each screen layout (a BMS map's file; a mapset can be sent by several)
  const behindMap = new Map();
  for (const s of G.screens || []) for (const b of s.behind || []) {
    if (b.kind !== 'part' || !b.id.startsWith('f:') || !RULES[s.file]) continue;
    const list = behindMap.get(b.id.slice(2)) || [];
    if (!list.includes(s.file)) list.push(s.file);
    behindMap.set(b.id.slice(2), list);
  }

  /** The program paths whose rules an item shows: itself, the program behind a screen, or every
   * program inside an area. */
  function programsOf(id) {
    if (typeof id !== 'string') return [];
    if (id.startsWith('f:')) {
      const p = id.slice(2);
      return RULES[p] ? [p] : behindMap.get(p) || [];
    }
    if (id.startsWith('r:')) {
      const r = (G.routes || [])[+id.slice(2)];
      return r && RULES[r.f] ? [r.f] : [];
    }
    if (id.startsWith('n:')) {
      const target = id.slice(2);
      const inside = (n) => { for (let x = n; x; x = nodeParent.get(x)) if (x === target) return true; return false; };
      return Object.keys(RULES).filter((p) => inside(files.get(p)?.n));
    }
    return [];
  }

  const where = (r) => [r[4], r[5] ? `copybook ${r[5]}` : '', r[2] ? `line ${r[2]}` : ''].filter(Boolean).join(' · ');
  const item = (r) => `<li class="${r[3] === 'code' ? 'code' : ''}"><span class="t">${r[3] === 'code' ? `<span class="k">from the code</span>` : ''}${h(r[0])}</span><span class="w">${h(where(r))}</span></li>`;
  /** Rules people can read first (the program's own messages), then the conditions as written. */
  const ordered = (list) => [...list.filter((r) => r[3] === 'message'), ...list.filter((r) => r[3] !== 'message')];
  function countLine(c) {
    const parts = [];
    if (c.validation) parts.push(plural(c.validation, 'check'));
    if (c.calculation) parts.push(plural(c.calculation, 'calculation'));
    if (c.decision) parts.push(`${plural(c.decision, 'decision')} (counted, not listed)`);
    return parts.join(', ');
  }
  const sum = (paths) => paths.reduce((t, p) => { const c = RULES[p].counts || {}; for (const k of ['validation', 'calculation', 'decision']) t[k] += c[k] || 0; return t; }, { validation: 0, calculation: 0, decision: 0 });

  function oneProgram(path) {
    const R = RULES[path];
    const list = ordered(R.rules || []);
    const shown = list.slice(0, SHOW);
    return {
      html: `<div class="sec"><h3>Business rules</h3><p class="zl-rcount">${h(countLine(R.counts || {}))}</p>${
        list.length ? `<ul class="zl-rules">${shown.map(item).join('')}</ul>${list.length > SHOW ? `<button type="button" class="zl-rmore">Show all ${list.length}</button>` : ''}` : ''}</div>`,
      top: true,
      bind: (el) => el?.querySelector('.zl-rmore')?.addEventListener('click', (ev) => {
        ev.stopPropagation();
        el.querySelector('.zl-rules').innerHTML = list.map(item).join('');
        ev.currentTarget.remove();
      }),
    };
  }

  function manyPrograms(paths) {
    const score = (p) => (RULES[p].rules || []).filter((r) => r[3] === 'message').length * 100 + (RULES[p].rules || []).length;
    const top = [...paths].sort((a, b) => score(b) - score(a) || a.localeCompare(b));
    const block = (p) => {
      const list = ordered(RULES[p].rules || []);
      const f = files.get(p);
      return `<div class="zl-rprog"><a data-go="f:${hk(p)}">${h(f?.name || p)}</a>${f?.d ? `<div class="rd">${h(f.d)}</div>` : ''}${
        list.length ? `<ul class="zl-rules">${list.slice(0, PER).map(item).join('')}</ul>${list.length > PER ? `<div class="more">+${list.length - PER} more in ${h(f?.name || p)}</div>` : ''}` : `<p class="zl-rcount">${h(countLine(RULES[p].counts || {}))}</p>`}</div>`;
    };
    return {
      html: `<div class="sec"><h3>Business rules</h3><p class="zl-rcount">${h(countLine(sum(paths)))} in ${plural(paths.length, 'program')}.</p>${
        top.slice(0, PROGRAMS).map(block).join('')}${top.length > PROGRAMS ? `<div class="more">+${top.length - PROGRAMS} more programs with rules</div>` : ''}</div>`,
      top: true,
    };
  }

  SC.addPanelSection('item', (id) => {
    if (!analyst()) return null;
    const paths = programsOf(id);
    if (!paths.length) return null;
    return paths.length === 1 && !String(id).startsWith('n:') ? oneProgram(paths[0]) : manyPrograms(paths);
  });

  SC.addPanelSection('overview', () => {
    if (!analyst()) return null;
    const paths = Object.keys(RULES);
    const c = sum(paths);
    return { html: `<div class="sec"><h3>Business rules</h3><p class="zl-rcount">${h(countLine(c))} in ${plural(paths.length, 'program')}. Open a screen, a program or an area to read what it checks.</p></div>` };
  });
})();
