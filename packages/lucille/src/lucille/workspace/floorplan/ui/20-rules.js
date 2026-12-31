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
.zl-rpills { display: flex; flex-wrap: wrap; gap: 6px; margin: 4px 0 10px; }
.zl-rpill { font-size: 11px; font-weight: 600; padding: 3px 9px; border-radius: 999px; background: rgba(var(--ink), .06); color: var(--text-2); }
.zl-rpill.val { background: rgba(140, 170, 238, .14); color: var(--frappe-blue, #8caaee); }
.zl-rpill.calc { background: rgba(166, 209, 137, .14); color: var(--frappe-green, #a6d189); }
:root[data-theme="light"] .zl-rpill.val { color: #0284c7; }
:root[data-theme="light"] .zl-rpill.calc { color: #059669; }
.zl-rcard { margin-top: 10px; padding: 10px 12px; border-radius: 12px; background: rgba(var(--ink), .035); border: 1px solid var(--hair); }
.zl-rhead { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
.zl-rhead > a { font-weight: 600; font-size: 13px; color: var(--text); cursor: pointer; text-decoration: none; }
.zl-rhead > a:hover { text-decoration: underline; }
.zl-rhead .rcnt { font-size: 11px; color: var(--text-3); white-space: nowrap; }
.zl-rcard .rd { font-size: 12px; color: var(--text-3); margin-top: 2px; line-height: 1.4; }
.zl-rules { list-style: none; margin: 8px 0 0; padding: 0; display: grid; gap: 6px; }
.zl-rules li { display: flex; align-items: flex-start; gap: 7px; font-size: 12.5px; line-height: 1.45; color: var(--text); }
.zl-rules li .t { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.zl-rules li .b { flex: none; font-size: 10px; font-weight: 600; letter-spacing: .03em; padding: 1px 6px; border-radius: 5px; margin-top: 2px; text-transform: uppercase; }
.zl-rules li .b.val { background: rgba(140, 170, 238, .14); color: var(--frappe-blue, #8caaee); }
.zl-rules li .b.calc { background: rgba(166, 209, 137, .14); color: var(--frappe-green, #a6d189); }
:root[data-theme="light"] .zl-rules li .b.val { color: #0284c7; }
:root[data-theme="light"] .zl-rules li .b.calc { color: #059669; }
.zl-rules li.io { opacity: .72; }
.zl-ropen { flex: none; display: inline-flex; align-items: center; justify-content: center; width: 22px; height: 22px; border: 0; background: none; padding: 0; border-radius: 6px; color: var(--text-3); opacity: .55; text-decoration: none; cursor: pointer; margin-top: 0; }
.zl-ropen svg.i { width: 13px; height: 13px; }
.zl-rules li:hover .zl-ropen, .zl-ropen:focus-visible { opacity: 1; color: var(--text); background: rgba(var(--ink), .08); }
.zl-rcount { font-size: 12px; color: var(--text-3); margin: 6px 0 0; }
.zl-rmore { border: 0; background: none; padding: 6px 0 0; font: inherit; font-size: 12px; font-weight: 500; color: var(--accent); cursor: pointer; }
.zl-rmore:hover { text-decoration: underline; }
`;
  document.head.appendChild(style);

  const analyst = () => !window.ZL_MODE || window.ZL_MODE() === 'analyst';
  const screenTitle = new Map();
  for (const s of G.screens || []) {
    if (s && s.file && s.name && !screenTitle.has(s.file)) {
      screenTitle.set(s.file, String(s.name).replace(/\s*\([A-Z0-9]{2,8}\)\s*$/, '').trim());
    }
  }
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

  const cleanDesc = (t) => String(t || '')
    .replace(/^(?:COBOL|PL\/I|Assembler|REXX)\s+program\s+behind\s+the\s+/i, 'Behind the ')
    .replace(/^(?:COBOL|PL\/I|Assembler|REXX)\s+program:\s*/i, '')
    .trim();
  const humanizeIdent = (s) => s
    .replace(/\b(?:WS|WK|LS|FD|IO|EIB|SQL|DFH|CICS)-([A-Z0-9-]+)\b/g, '$1')
    .replace(/\b([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+)\b/g, (m) => m.split('-').map((w) => w.charAt(0) + w.slice(1).toLowerCase()).join(' '));
  const formatRule = (r) => {
    let text = String(r[0] || '');
    if (r[3] === 'code') {
      text = text.replace(/^(?:Checks|Calculates)\s+/i, '');
      text = humanizeIdent(text);
    }
    return text;
  };
  const byName = new Map();
  for (const f of G.files || []) if (f && f.name) byName.set(String(f.name).toUpperCase(), f.p);
  const isIoRule = (r) => r[3] === 'code' && /\b(?:IO-STAT|FILE-STAT|SQLCODE|EIBRESP|RETURN-CODE)\b/i.test(String(r[0] || ''));
  function hasCodeViewer() {
    if (window.FLOORPLAN_FEATURES && typeof window.FLOORPLAN_FEATURES.codeViewer === 'boolean') {
      return window.FLOORPLAN_FEATURES.codeViewer;
    }
    return typeof window.ZL_OPEN_CODE === 'function';
  }
  const item = (r, path) => {
    const isCalc = r[1] === 'calculation';
    const cls = isIoRule(r) ? ' class="io"' : '';
    const targetPath = (r[5] && byName.get(String(r[5]).toUpperCase())) || path;
    const line = r[2] || 1;
    const loc = `${targetPath}${r[2] ? ':' + r[2] : ''}${r[4] ? ' · ' + r[4] : ''}`;
    const ctx = `Business Rule · ${isCalc ? 'CALC' : 'CHECK'}${r[4] ? ' · ' + r[4] : ''} · L${line}`;
    const ico = SC.iconI ? SC.iconI('open') : '';
    let openBtn = '';
    if (hasCodeViewer()) {
      openBtn = targetPath
        ? `<button type="button" class="zl-ropen" data-rule-path="${hk(targetPath)}" data-rule-line="${hk(String(line))}" data-rule-ctx="${hk(ctx)}" title="View source (${hk(loc)})" aria-label="View source (${hk(loc)})">${ico}</button>`
        : '';
    } else {
      const url = targetPath && SC.editorUrl ? SC.editorUrl(targetPath, line) : null;
      openBtn = url
        ? `<a class="zl-ropen" href="${hk(url)}" title="Open in editor (${hk(loc)})" aria-label="Open in editor (${hk(loc)})">${ico}</a>`
        : targetPath ? `<a class="zl-ropen" data-go="f:${hk(targetPath)}" title="Show in map (${hk(loc)})" aria-label="Show in map (${hk(loc)})">${ico}</a>` : '';
    }
    return `<li${cls}><span class="b ${isCalc ? 'calc' : 'val'}">${isCalc ? 'Calc' : 'Check'}</span><span class="t">${h(formatRule(r))}</span>${openBtn}</li>`;
  };
  const bindRuleOpen = (root) => {
    root?.querySelectorAll('.zl-ropen[data-rule-path]').forEach((el) => {
      if (el.dataset.ruleWired) return;
      el.dataset.ruleWired = '1';
      el.addEventListener('click', (ev) => {
        const target = el.dataset.rulePath;
        if (!target) return;
        ev.preventDefault();
        ev.stopPropagation();
        const line = +el.dataset.ruleLine || 1;
        if (hasCodeViewer() && typeof window.ZL_OPEN_CODE === 'function') {
          window.ZL_OPEN_CODE(target, { line, context: el.dataset.ruleCtx || '', triggerEl: el });
        } else {
          const url = SC.editorUrl ? SC.editorUrl(target, line) : null;
          if (url) location.href = url;
          else SC.reveal('f:' + target);
        }
      });
    });
  };
  /** Plain-English validation messages first, then calculations, then other checks (low-level I/O last). */
  const ordered = (list) => [
    ...list.filter((r) => r[3] === 'message'),
    ...list.filter((r) => r[3] !== 'message' && r[1] === 'calculation'),
    ...list.filter((r) => r[3] !== 'message' && r[1] !== 'calculation' && !isIoRule(r)),
    ...list.filter((r) => r[3] !== 'message' && r[1] !== 'calculation' && isIoRule(r)),
  ];
  function pillsHTML(c) {
    const out = [];
    if (c.validation) out.push(`<span class="zl-rpill val">${h(plural(c.validation, 'validation'))}</span>`);
    if (c.calculation) out.push(`<span class="zl-rpill calc">${h(plural(c.calculation, 'calculation'))}</span>`);
    if (c.decision) out.push(`<span class="zl-rpill">${h(plural(c.decision, 'decision'))}</span>`);
    return out.length ? `<div class="zl-rpills">${out.join('')}</div>` : '';
  }
  function countLine(c) {
    const parts = [];
    if (c.validation) parts.push(plural(c.validation, 'validation'));
    if (c.calculation) parts.push(plural(c.calculation, 'calculation'));
    if (c.decision) parts.push(plural(c.decision, 'decision'));
    return parts.join(' · ');
  }
  const sum = (paths) => paths.reduce((t, p) => { const c = RULES[p].counts || {}; for (const k of ['validation', 'calculation', 'decision']) t[k] += c[k] || 0; return t; }, { validation: 0, calculation: 0, decision: 0 });

  function oneProgram(path) {
    const R = RULES[path];
    const list = ordered(R.rules || []);
    const shown = list.slice(0, SHOW);
    return {
      html: `<div class="sec"><h3>Business rules</h3>${pillsHTML(R.counts || {})}${
        list.length ? `<ul class="zl-rules">${shown.map((r) => item(r, path)).join('')}</ul>${list.length > SHOW ? `<button type="button" class="zl-rmore" data-all="1">Show all ${list.length} rules</button>` : ''}` : '<p class="zl-rcount">Branching logic only; no explicit validation messages or formulas extracted.</p>'}</div>`,
      top: true,
      bind: (el) => {
        bindRuleOpen(el);
        const btn = el?.querySelector('.zl-rmore');
        if (!btn) return;
        let open = false;
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          open = !open;
          el.querySelector('.zl-rules').innerHTML = (open ? list : shown).map((r) => item(r, path)).join('');
          btn.textContent = open ? 'Show fewer' : `Show all ${list.length} rules`;
          bindRuleOpen(el);
        });
      },
    };
  }

  function manyPrograms(paths) {
    const score = (p) => (RULES[p].rules || []).filter((r) => r[3] === 'message').length * 100 + (RULES[p].rules || []).length;
    const sorted = [...paths].sort((a, b) => score(b) - score(a) || a.localeCompare(b));
    const lists = new Map(sorted.map((p) => [p, ordered(RULES[p].rules || [])]));
    const block = (p, idx) => {
      const list = lists.get(p) || [];
      const f = files.get(p);
      const label = screenTitle.get(p) || f?.name || p;
      const desc = cleanDesc(f?.d);
      const c = RULES[p].counts || {};
      const badge = list.length ? plural(list.length, 'rule') : c.decision ? plural(c.decision, 'decision') : '';
      return `<div class="zl-rcard" data-rprog="${idx}"><div class="zl-rhead"><a data-go="f:${hk(p)}">${h(label)}</a>${badge ? `<span class="rcnt">${h(badge)}</span>` : ''}</div>${desc ? `<div class="rd">${h(desc)}</div>` : ''}${
        list.length
          ? `<ul class="zl-rules">${list.slice(0, PER).map((r) => item(r, p)).join('')}</ul>${list.length > PER ? `<button type="button" class="zl-rmore" data-expand="${idx}">Show all ${list.length} rules</button>` : ''}`
          : `<p class="zl-rcount">${h(countLine(c) || 'No rules listed')}</p>`}</div>`;
    };
    return {
      html: `<div class="sec"><h3>Business rules</h3>${pillsHTML(sum(paths))}${
        sorted.slice(0, PROGRAMS).map(block).join('')}${sorted.length > PROGRAMS ? `<button type="button" class="zl-rmore" data-more-progs>Show all ${sorted.length} components</button>` : ''}</div>`,
      top: true,
      bind: (el) => {
        if (!el) return;
        const wire = (root) => {
          bindRuleOpen(root);
          root.querySelectorAll('[data-expand]').forEach((btn) => {
            if (btn.dataset.wired) return;
            btn.dataset.wired = '1';
            const idx = +btn.dataset.expand;
            const prog = sorted[idx];
            const list = lists.get(prog) || [];
            let open = false;
            btn.addEventListener('click', (ev) => {
              ev.stopPropagation();
              open = !open;
              const card = btn.closest('.zl-rcard');
              card.querySelector('.zl-rules').innerHTML = (open ? list : list.slice(0, PER)).map((r) => item(r, prog)).join('');
              btn.textContent = open ? 'Show fewer' : `Show all ${list.length} rules`;
              bindRuleOpen(card);
            });
          });
        };
        wire(el);
        const more = el.querySelector('[data-more-progs]');
        if (more) {
          more.addEventListener('click', (ev) => {
            ev.stopPropagation();
            more.insertAdjacentHTML('beforebegin', sorted.slice(PROGRAMS).map((p, k) => block(p, PROGRAMS + k)).join(''));
            more.remove();
            wire(el);
            el.querySelectorAll('[data-go]').forEach((a) => a.addEventListener('click', (e) => { e.preventDefault(); SC.reveal(a.dataset.go); }));
          });
        }
      },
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
