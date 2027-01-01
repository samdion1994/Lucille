// lucille: "Unit test with mocks" on a COBOL program's details. List what the program depends on
// (CALLed programs, files, EXEC SQL / CICS / DLI, ACCEPT), pick which to keep real (everything is
// mocked unless picked), and generate the whole .cut suite with `lu mock generate`. Listing and
// generating need `lu floorplan serve` (lucille.workspace.floorplan.mocks); an exported map shows
// the commands to run instead. Shown in Developer mode only (10-modes.js redraws the panel on a switch).
(() => {
  const SC = window.Floorplan;
  if (!SC) return;
  const G = SC.graph;
  const { h, hk } = SC;
  const SERVER = window.FLOORPLAN_SERVER;
  const canRun = !!(SERVER && SERVER.token && !SC.exported);

  // A COBOL program, as the scan classed the file (graph.py writes its kind).
  const programs = new Set((G.files || []).filter((f) => f.l === 'COBOL' && f.kind === 'program').map((f) => f.p));
  if (!programs.size) return;
  const fileKinds = new Map((G.files || []).map((f) => [f.p, f.kind]));
  const bookDirs = (p) => [...new Set((G.links || []).filter((l) => {
    if (l.k !== 'import' || l.a !== 'f:' + p || !String(l.b).startsWith('f:')) return false;
    const target = String(l.b).slice(2);
    return (fileKinds.get(target) ?? 'copybook') === 'copybook';
  }).map((l) => String(l.b).slice(2).split('/').slice(0, -1).join('/') || '.'))];

  const style = document.createElement('style');
  style.textContent = `
.mk-intro { font-size: 12.5px; color: var(--text-3); line-height: 1.5; margin: 0 0 10px; }
.mk-list { display: flex; flex-direction: column; gap: 2px; margin: 0 0 10px; }
.mk-row { display: grid; grid-template-columns: 1fr auto; gap: 4px 10px; align-items: center; padding: 8px 10px; border-radius: 12px; background: rgba(var(--ink), .03); }
.mk-row.real { background: color-mix(in srgb, var(--accent, #4f8fd6) 10%, transparent); }
.mk-row.mk-focus { box-shadow: 0 0 0 1.5px var(--accent, #babbf1); background: color-mix(in srgb, var(--accent, #babbf1) 14%, transparent); }
.mk-n { font-family: var(--mono); font-size: 12.5px; color: var(--text); word-break: break-all; }
.mk-k { display: inline-block; font-family: var(--mono); font-size: 10px; letter-spacing: .04em; text-transform: uppercase; color: var(--text-3); background: rgba(var(--ink), .06); border-radius: 6px; padding: 1px 6px; margin-right: 6px; vertical-align: 1px; }
.mk-d { grid-column: 1 / -1; font-size: 11.5px; color: var(--text-3); line-height: 1.45; }
.mk-why { grid-column: 1 / -1; font-size: 11.5px; color: var(--text-3); line-height: 1.45; }
.mk-seg { display: inline-flex; border-radius: 999px; background: rgba(var(--ink), .06); padding: 2px; }
.mk-seg button { border: 0; background: none; font: inherit; font-size: 11.5px; padding: 3px 10px; border-radius: 999px; color: var(--text-3); cursor: pointer; }
.mk-seg button.on { background: var(--on); color: var(--on-text); }
.mk-seg button:disabled { cursor: not-allowed; opacity: .6; }
.mk-seg.locked { opacity: .65; }
.mk-form { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; font-size: 12.5px; margin: 6px 0 10px; }
.mk-form label { color: var(--text-3); }
.mk-form select { height: 30px; border: 0; border-radius: 10px; padding: 0 10px; background: rgba(var(--ink), .06); color: var(--text); font: inherit; font-size: 12.5px; }
.mk-form select:disabled { opacity: .6; cursor: not-allowed; }
.mk-sum { font-size: 12px; color: var(--text-3); margin: 0 0 6px; }
.mk-link { border: 0; background: none; padding: 0; font: inherit; color: var(--accent, #4f8fd6); text-decoration: underline; text-underline-offset: 2px; cursor: pointer; }
.mk-link:disabled { opacity: .55; cursor: not-allowed; }
.mk-cmd { display: flex; gap: 6px; align-items: flex-start; margin: 6px 0; }
.mk-cmd code { flex: 1; font-family: var(--mono); font-size: 11px; background: rgba(var(--ink), .05); border-radius: 10px; padding: 8px 10px; word-break: break-all; color: var(--text-2); }
.mk-note { font-size: 12px; color: var(--text-3); line-height: 1.5; margin: 6px 0; }
.mk-bad { color: var(--bad, #c0503a); }
.mk-ok { font-size: 12.5px; line-height: 1.5; margin: 8px 0 4px; padding: 10px 12px; border-radius: 12px; background: color-mix(in srgb, var(--good, #2f9e72) 12%, transparent); color: var(--text); }
.mk-ok code, .mk-note code { font-family: var(--mono); font-size: 11.5px; }
.mk-msgs { margin: 6px 0 0; max-height: 180px; overflow: auto; font-family: var(--mono); font-size: 11px; line-height: 1.5; background: rgba(var(--ink), .04); border-radius: 10px; padding: 8px 10px; white-space: pre-wrap; color: var(--text-2); }
.mk-seg button:focus-visible, .mk-form select:focus-visible, .mk-link:focus-visible, .mk-line:focus-visible, [data-mk] button:focus-visible, [data-mk] summary:focus-visible { outline: 2px solid var(--ring, var(--accent, #4f8fd6)); outline-offset: 2px; }
.mk-line { border: 0; background: none; padding: 0 2px; border-radius: 4px; font-family: var(--mono); font-size: inherit; color: var(--accent, #4f8fd6); cursor: pointer; text-decoration: none; }
.mk-line:hover { text-decoration: underline; background: rgba(var(--ink), .07); }
`;
  document.head.appendChild(style);

  const quote = (a) => /^[\w@%+=:,./-]+$/.test(a) ? a : `'${a.replace(/'/g, `'"'"'`)}'`;
  const join = (argv) => 'lu ' + argv.map(quote).join(' ');
  const folderOf = (p) => p.split('/').slice(0, -1).join('/');
  const resolveRelPosix = (baseDir, rel) => {
    const raw = String(rel || '').replace(/\\/g, '/').trim();
    if (!raw || raw.startsWith('/')) return '';
    const parts = [String(baseDir || '').replace(/\\/g, '/'), raw].filter(Boolean).join('/').split('/');
    const out = [];
    for (const seg of parts) {
      if (!seg || seg === '.') continue;
      if (seg === '..') {
        if (!out.length) return '';
        out.pop();
      } else {
        out.push(seg);
      }
    }
    return out.join('/');
  };
  const extra = (dirs) => dirs.flatMap((d) => ['--extra-copybook-path', d]);
  const KIND = { call: 'Call', dyncall: 'Dynamic call', file: 'File', sql: 'SQL', cics: 'CICS', dli: 'DL/I', accept: 'Accept', initiate: 'Initiate', generate: 'Generate', terminate: 'Terminate' };

  // One state per program, kept while the map is open (re-selecting shows it again).
  const views = new Map();
  const viewOf = (p) => { if (!views.has(p)) views.set(p, { list: null, error: null, busy: false, real: new Set(), scenarios: 'happy', result: null }); return views.get(p); };

  function generateArgv(p, v, force = false) {
    const argv = ['mock', 'generate', p, ...extra(v.list?.dirs || bookDirs(p))];
    if (v.scenarios !== 'happy') argv.push('--scenarios', v.scenarios);
    for (const d of v.list?.dependencies || []) {
      if (!v.real.has(d.id)) continue;
      if (d.kind === 'call' && d.real.source) {
        const norm = resolveRelPosix(folderOf(p), d.real.source) || [folderOf(p), d.real.source].filter(Boolean).join('/');
        argv.push('--real', norm);
      } else if (d.kind === 'file') argv.push('--real-file', d.name);
    }
    if (force) argv.push('--force');
    return argv;
  }

  function hasCodeViewer() {
    if (window.FLOORPLAN_FEATURES && typeof window.FLOORPLAN_FEATURES.codeViewer === 'boolean') {
      return window.FLOORPLAN_FEATURES.codeViewer;
    }
    return typeof window.ZL_OPEN_CODE === 'function';
  }

  function lineButtonsHtml(p, lines, ctx) {
    if (!Array.isArray(lines) || !lines.length) return '';
    if (!hasCodeViewer()) {
      return `line${lines.length > 1 ? 's' : ''} ${h(lines.slice(0, 6).join(', '))}${lines.length > 6 ? ', …' : ''}`;
    }
    const btns = lines.slice(0, 6).map((ln) => `<button type="button" class="mk-line" data-mk-code="${hk(p)}" data-mk-line="${hk(String(ln))}" data-mk-ctx="${hk(`${ctx} · L${ln}`)}" title="View line ${hk(String(ln))} in source" aria-label="View line ${hk(String(ln))} in source">${h(String(ln))}</button>`);
    return `line${lines.length > 1 ? 's' : ''} ${btns.join(', ')}${lines.length > 6 ? ', …' : ''}`;
  }

  function detailHtml(p, d) {
    const ctx = `Mock · ${KIND[d.kind] || d.kind} ${d.name}`;
    const lines = lineButtonsHtml(p, d.lines, ctx);
    if (d.kind === 'file') return `${h(`${d.organization}${d.dd ? ` · DD ${d.dd}` : ''} · ${d.operations.join(', ')}`)} · ${lines}`;
    if (d.kind === 'call' || d.kind === 'dyncall') {
      const srcPath = d.real?.source ? resolveRelPosix(folderOf(p), d.real.source) : '';
      let srcBtn = '';
      if (d.real?.source) {
        srcBtn = hasCodeViewer() && srcPath
          ? `source <button type="button" class="mk-line" data-mk-code="${hk(srcPath)}" data-mk-line="1" data-mk-ctx="${hk(`Called program · ${d.name}`)}" title="View ${hk(srcPath)}">${h(d.real.source)}</button> · `
          : `source ${h(d.real.source)} · `;
      }
      return `${d.mq ? 'MQ · ' : ''}${srcBtn}${lines}`;
    }
    if (d.statement) return `${h(d.statement)} · ${lines}`;
    return lines;
  }

  let focusTarget = null;
  let pendingFocus = null;
  let focusSeq = 0;

  function matchesFocus(p, d) {
    if (!focusTarget || focusTarget.path !== p || !d) return false;
    const lineNum = Math.floor(Number(focusTarget.line) || 0);
    if (lineNum > 0 && Array.isArray(d.lines) && d.lines.some((ln) => Number(ln) === lineNum)) {
      return true;
    }
    const tgt = String(focusTarget.target || '').trim().toUpperCase();
    if (tgt) {
      const dName = String(d.name || '').trim().toUpperCase();
      const dId = String(d.id || '').trim().toUpperCase();
      if (dName === tgt || dId === tgt || dId.endsWith(':' + tgt)) return true;
    }
    const bnd = String(focusTarget.boundary || '').trim().toLowerCase();
    if (bnd && !tgt && !lineNum) {
      const k = String(d.kind || '').toLowerCase();
      if (k === bnd || (bnd === 'call' && k === 'dyncall')) return true;
    }
    return false;
  }

  function rowHtml(p, d, v) {
    const locked = !!d.real.reason;
    const disabled = locked || v.busy;
    const real = v.real.has(d.id);
    const focused = matchesFocus(p, d);
    const cls = ['mk-row', real ? 'real' : '', focused ? 'mk-focus' : ''].filter(Boolean).join(' ');
    const together = d.kind === 'file' && d.partners?.length ? ` Kept real together with ${d.partners.join(', ')} (one statement opens or closes them all).` : '';
    return `<div class="${cls}" data-mk-id="${hk(d.id)}">
      <div><span class="mk-k">${h(KIND[d.kind] || d.kind)}</span><span class="mk-n">${h(d.name)}</span></div>
      <div class="mk-seg ${locked ? 'locked' : ''}" role="group" aria-label="${h(d.name)}" ${locked ? `title="${h(d.real.reason)}"` : ''}>
        <button type="button" data-mk-mock class="${real ? '' : 'on'}" aria-pressed="${real ? 'false' : 'true'}" ${disabled ? 'disabled' : ''}>Mock</button><button type="button" data-mk-real class="${real ? 'on' : ''}" aria-pressed="${real ? 'true' : 'false'}" ${disabled ? 'disabled' : ''}>Real</button></div>
      <div class="mk-d">${detailHtml(p, d)}</div>
      ${locked ? `<div class="mk-why">Always mocked: ${h(d.real.reason)}</div>` : together ? `<div class="mk-why">${h(together.trim())}</div>` : ''}
    </div>`;
  }

  function fileButtonHtml(rawPath, ctx) {
    if (!hasCodeViewer()) return `<code>${h(rawPath || '')}</code>`;
    const clean = resolveRelPosix('', rawPath);
    if (!clean) return `<code>${h(rawPath || '')}</code>`;
    return `<button type="button" class="mk-line" data-mk-code="${hk(clean)}" data-mk-line="1" data-mk-ctx="${hk(ctx)}" title="View ${hk(clean)} in source" aria-label="View ${hk(clean)} in source"><code>${h(rawPath)}</code></button>`;
  }

  function resultHtml(v) {
    const r = v.result;
    if (!r) return '';
    if (r.error) return `<div class="mk-note mk-bad">${h(r.error)}</div>`;
    const msgs = (r.messages || []).length ? `<details><summary class="mk-note">What lu mock said (${r.messages.length})</summary><div class="mk-msgs">${h(r.messages.join('\n'))}</div></details>` : '';
    if (r.ok) {
      const cutHtml = r.cutFile ? fileButtonHtml(r.cutFile, 'Generated mock suite') : '<code></code>';
      const data = (r.dataFiles || []).length ? `<br>Data for the real files: ${r.dataFiles.map((f) => fileButtonHtml(f, 'Generated mock data')).join(', ')}` : '';
      return `<div class="mk-ok" data-mk-done>Wrote ${h(String(r.testCases ?? 0))} test case${r.testCases === 1 ? '' : 's'} to ${cutHtml}${data}<br><span class="mk-note">Ran <code>${h(r.command || '')}</code></span><br><span class="mk-note">Next: <code>${h(r.lint || 'lu mock lint')}</code>, then <code>lu mock run</code> where GnuCOBOL is installed.</span></div>${msgs}`;
    }
    if (r.exists) return `<div class="mk-note mk-bad">${h(r.problems[0] || 'The suite already exists.')}</div><div class="actions"><button type="button" class="btn soft" data-mk-force ${v.busy ? 'disabled' : ''}>Overwrite it</button></div>${msgs}`;
    return `<div class="mk-note mk-bad">${h((r.problems || []).join(' ') || 'Generating failed.')}</div>${msgs}`;
  }

  function bodyHtml(p, v) {
    if (!canRun) {
      const dirs = extra(bookDirs(p));
      const list = join(['mock', 'dependencies', p, ...dirs]);
      const gen = join(['mock', 'generate', p, ...dirs]);
      return `<p class="mk-intro">Mock the program's calls, files, SQL, CICS, DL/I and console input, and keep the ones you pick real. This is a copy of the map: run <b>lu floorplan serve</b> to pick from here, or run these from the repository.</p>
        <div class="mk-note">See every dependency, and which can be kept real:</div><div class="mk-cmd"><code>${h(list)}</code><button type="button" class="btn soft" data-mk-copy>Copy</button></div>
        <div class="mk-note">Generate the suite with everything mocked (add <code>--real SUB.cbl</code> or <code>--real-file FD</code> to keep one real):</div><div class="mk-cmd"><code>${h(gen)}</code><button type="button" class="btn soft" data-mk-copy>Copy</button></div>`;
    }
    if (!v.list) {
      return `<p class="mk-intro">Mock the program's calls, files, SQL, CICS, DL/I and console input, and keep the ones you pick real, then generate the whole <code>.cut</code> suite.</p>
        ${v.error ? `<div class="mk-note mk-bad">${h(v.error)}</div>` : ''}
        <div class="actions"><button type="button" class="btn primary" data-mk-load ${v.busy ? 'disabled' : ''}>${v.busy ? 'Reading the program…' : 'Show its dependencies'}</button></div>`;
    }
    const deps = v.list.dependencies;
    const realable = deps.filter((d) => !d.real.reason);
    const problems = (v.list.problems || []).map((x) => `<div class="mk-note mk-bad">${h(x.message)}</div>`).join('');
    const cvEnabled = hasCodeViewer();
    const unsupported = (v.list.unsupported || []).length ? `<div class="mk-note">No mock covers ${v.list.unsupported.length} statement${v.list.unsupported.length > 1 ? 's' : ''}: ${v.list.unsupported.map((u) => (cvEnabled ? `${h(u.label)} (line <button type="button" class="mk-line" data-mk-code="${hk(p)}" data-mk-line="${hk(String(u.line))}" data-mk-ctx="${hk(`Unsupported · ${u.label} · L${u.line}`)}" title="View line ${hk(String(u.line))} in source">${h(String(u.line))}</button>)` : `${h(u.label)} (line ${h(String(u.line))})`)).join(', ')}. Test cases reaching them are refused.</div>` : '';
    const sum = `${deps.length} dependenc${deps.length === 1 ? 'y' : 'ies'} · ${v.real.size} kept real · ${deps.length - v.real.size} mocked`;
    return `<p class="mk-intro">Everything is mocked unless you keep it real. ${realable.length ? `${realable.length} of these can run for real.` : 'None of these can run for real here.'}</p>
      ${problems}
      ${deps.length ? `<div class="mk-sum">${h(sum)}${realable.length ? ` · <button type="button" class="mk-link" data-mk-all ${v.busy ? 'disabled' : ''}>keep all real</button> · <button type="button" class="mk-link" data-mk-none ${v.busy ? 'disabled' : ''}>mock all</button>` : ''}</div><div class="mk-list">${deps.map((d) => rowHtml(p, d, v)).join('')}</div>` : '<div class="mk-note">The program has no boundary to mock.</div>'}
      ${unsupported}
      <div class="mk-form"><label for="mk-sc">Test cases</label><select id="mk-sc" ${v.busy ? 'disabled' : ''}>${[['happy', 'One happy path'], ['branches', 'One per branch'], ['all', 'Branches and edge cases']].map(([k, t]) => `<option value="${k}" ${v.scenarios === k ? 'selected' : ''}>${t}</option>`).join('')}</select>
        <button type="button" class="btn primary" data-mk-gen ${v.busy ? 'disabled' : ''}>${v.busy ? 'Generating…' : 'Generate the .cut suite'}</button></div>
      <div class="mk-cmd"><code data-mk-cmdtext>${h(join(generateArgv(p, v)))}</code><button type="button" class="btn soft" data-mk-copy>Copy</button></div>
      <div data-mk-result aria-live="polite">${resultHtml(v)}</div>`;
  }

  async function post(path, body) {
    try {
      const r = await fetch(path, { method: 'POST', headers: { 'content-type': 'application/json', 'x-floorplan-token': SERVER.token }, body: JSON.stringify(body) });
      const text = await r.text();
      let payload = null;
      try { payload = text ? JSON.parse(text) : null; } catch { payload = null; }
      if (!r.ok) {
        const msg = payload && typeof payload.error === 'string' && payload.error.trim()
          ? payload.error
          : `The map server answered ${r.status}.`;
        return { error: msg };
      }
      return payload && typeof payload === 'object' ? payload : { error: 'Unexpected response from the map server.' };
    } catch { return { error: 'Could not reach the map server.' }; }
  }

  // The section on screen now: the viewer re-renders the panel (another card picked, then this
  // one again) while a command runs, so the one captured before the await may be detached.
  const live = (el, p) => (el && el.isConnected ? el : [...document.querySelectorAll('[data-mk]')].find((x) => x.dataset.mk === p) || null);

  function paint(el, p) {
    const at = live(el, p);
    if (!at) return null;
    at.querySelector('[data-mk-body]').innerHTML = bodyHtml(p, viewOf(p));
    bind(at, p);
    return at;
  }

  function scrollMockEl(el, block = 'nearest') {
    try { el?.scrollIntoView?.({ behavior: 'smooth', block }); } catch {
      try { el?.scrollIntoView?.(); } catch { /* ignore */ }
    }
  }

  async function load(el, p) {
    const v = viewOf(p);
    if (v.busy) return;
    v.busy = true; v.error = null; paint(el, p);
    const r = await post('/api/mock/dependencies', { program: p });
    v.busy = false;
    if (r.error || !Array.isArray(r.dependencies)) v.error = r.error || 'Listing the dependencies failed.';
    else { v.list = { ...r, dirs: bookDirs(p) }; v.real = new Set(); }
    const at = paint(el, p);
    if (at && focusTarget && focusTarget.path === p) {
      const hit = at.querySelector?.('.mk-row.mk-focus');
      scrollMockEl(hit || at, hit ? 'nearest' : 'start');
    }
  }

  async function generate(el, p, force) {
    const v = viewOf(p);
    if (v.busy) return;
    v.busy = true; v.result = null; paint(el, p);
    v.result = await post('/api/mock/generate', { program: p, real: [...v.real], scenarios: v.scenarios, force });
    v.busy = false;
    paint(el, p)?.querySelector('[data-mk-result]')?.scrollIntoView({ block: 'nearest' });
  }

  function setReal(v, d, on) {
    // Files one statement names together are real together or not at all.
    const group = [d, ...(d.partners || []).map((n) => v.list.dependencies.find((x) => x.id === 'file:' + n)).filter(Boolean)];
    for (const x of group) { if (x.real.reason) continue; if (on) v.real.add(x.id); else v.real.delete(x.id); }
    v.result = null;
  }

  function bind(el, p) {
    const v = viewOf(p);
    const on = (sel, fn) => el.querySelectorAll(sel).forEach((b) => b.addEventListener('click', (ev) => { ev.preventDefault(); ev.stopPropagation(); fn(b); }));
    on('[data-mk-load]', () => load(el, p));
    on('[data-mk-real], [data-mk-mock]', (b) => {
      if (v.busy) return;
      const d = v.list.dependencies.find((x) => x.id === b.closest('[data-mk-id]').dataset.mkId);
      if (d && !d.real.reason) { setReal(v, d, b.hasAttribute('data-mk-real')); paint(el, p); }
    });
    on('[data-mk-all]', () => { if (v.busy) return; for (const d of v.list.dependencies) if (!d.real.reason) v.real.add(d.id); v.result = null; paint(el, p); });
    on('[data-mk-none]', () => { if (v.busy) return; v.real.clear(); v.result = null; paint(el, p); });
    on('[data-mk-gen]', () => generate(el, p, false));
    on('[data-mk-force]', () => generate(el, p, true));
    on('[data-mk-code]', (b) => window.ZL_OPEN_CODE?.(b.dataset.mkCode, { line: +b.dataset.mkLine || 1, context: b.dataset.mkCtx || '', triggerEl: b }));
    on('[data-mk-copy]', (b) => SC.copy(b.previousElementSibling.textContent, { select: b.previousElementSibling }).then((ok) => {
      if (!ok) return;
      b.textContent = 'Copied';
      clearTimeout(b._mkCopyTimer);
      b._mkCopyTimer = setTimeout(() => { if (b.isConnected) b.textContent = 'Copy'; }, 2000);
    }));
    el.querySelector('#mk-sc')?.addEventListener('change', (ev) => {
      if (v.busy) return;
      v.scenarios = ev.target.value;
      const c = el.querySelector('[data-mk-cmdtext]');
      if (c) c.textContent = join(generateArgv(p, v));
      const cb = el.querySelector('[data-mk-copy]');
      if (cb) { clearTimeout(cb._mkCopyTimer); cb.textContent = 'Copy'; }
    });
  }

  function activatePendingFocus(el, p) {
    if (!pendingFocus || pendingFocus.path !== p) return;
    pendingFocus = null;
    const at = live(el, p);
    if (!at) return;
    const v = viewOf(p);
    if (v.list) {
      const updated = paint(at, p) || at;
      const hit = updated.querySelector?.('.mk-row.mk-focus');
      scrollMockEl(hit || updated, hit ? 'nearest' : 'start');
    } else {
      scrollMockEl(at, 'start');
      if (canRun && !v.busy) load(at, p);
    }
  }

  const developer = () => !window.ZL_MODE || window.ZL_MODE() === 'developer';
  const forcedPrograms = new Set();

  SC.addPanelSection('item', (id) => {
    if (typeof id !== 'string' || !id.startsWith('f:') || !programs.has(id.slice(2))) return null;
    const p = id.slice(2);
    if (!developer() && !forcedPrograms.has(p)) return null;
    return {
      html: `<div class="sec" data-mk="${hk(p)}"><h3>Unit test with mocks</h3><div data-mk-body>${bodyHtml(p, viewOf(p))}</div></div>`,
      bind: (el) => {
        if (!el) return;
        bind(el, p);
        if (pendingFocus && pendingFocus.path === p) {
          const run = () => activatePendingFocus(el, p);
          if (typeof requestAnimationFrame === 'function') requestAnimationFrame(run);
          else setTimeout(run, 0);
        }
      },
    };
  });

  function focusProgram(path, opts = {}) {
    const p = String(path || '').replace(/^f:/, '').trim();
    if (!p) return false;
    const o = opts && typeof opts === 'object' ? opts : {};
    focusTarget = {
      path: p,
      name: String(o.name || '').trim(),
      line: Math.max(0, Math.floor(Number(o.line) || 0)),
      target: String(o.target || '').trim(),
      boundary: String(o.boundary || '').trim(),
    };
    const id = 'f:' + p;
    if (programs.has(p)) forcedPrograms.add(p);
    if (typeof window !== 'undefined' && typeof window.Floorplan?.setPanelOpen === 'function') {
      window.Floorplan.setPanelOpen(true);
    } else if (typeof document !== 'undefined') {
      document.body?.classList?.remove('no-panel');
      document.getElementById?.('btn-panel')?.setAttribute?.('aria-expanded', 'true');
    }
    const existing = live(null, p);
    if (programs.has(p)) {
      const seq = ++focusSeq;
      pendingFocus = { path: p, seq };
      setTimeout(() => { if (pendingFocus && pendingFocus.seq === seq) pendingFocus = null; }, 5000);
      if (existing) {
        activatePendingFocus(existing, p);
        return true;
      }
      if (SC.state?.selected === id && typeof SC.refreshPanel === 'function') {
        SC.refreshPanel();
        return true;
      }
      if (typeof SC.exists === 'function' && SC.exists(id)) {
        if (typeof SC.reveal === 'function') SC.reveal(id);
        else SC.go?.(id);
        return true;
      }
      return false;
    }
    if (typeof SC.exists === 'function' && SC.exists(id)) {
      if (typeof SC.reveal === 'function') SC.reveal(id);
      else SC.go?.(id);
      SC.toast?.('Mock unit tests are available for COBOL programs.');
      return true;
    }
    return false;
  }

  window.FloorplanMocks = { programs, views, focusProgram };
  if (typeof window.ZL_OPEN_MOCK_FOR_PROGRAM !== 'function') {
    window.ZL_OPEN_MOCK_FOR_PROGRAM = (path, opts) => focusProgram(path, opts || {});
  }
})();
