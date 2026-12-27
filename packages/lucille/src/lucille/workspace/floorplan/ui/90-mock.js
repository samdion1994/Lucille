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
.mk-seg button:focus-visible, .mk-form select:focus-visible, .mk-link:focus-visible, [data-mk] button:focus-visible, [data-mk] summary:focus-visible { outline: 2px solid var(--ring, var(--accent, #4f8fd6)); outline-offset: 2px; }
`;
  document.head.appendChild(style);

  const quote = (a) => /^[\w@%+=:,./-]+$/.test(a) ? a : `'${a.replace(/'/g, `'"'"'`)}'`;
  const join = (argv) => 'lu ' + argv.map(quote).join(' ');
  const folderOf = (p) => p.split('/').slice(0, -1).join('/');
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
      if (d.kind === 'call' && d.real.source) argv.push('--real', [folderOf(p), d.real.source].filter(Boolean).join('/'));
      else if (d.kind === 'file') argv.push('--real-file', d.name);
    }
    if (force) argv.push('--force');
    return argv;
  }

  function detail(d) {
    const lines = `line${d.lines.length > 1 ? 's' : ''} ${d.lines.slice(0, 6).join(', ')}${d.lines.length > 6 ? ', …' : ''}`;
    if (d.kind === 'file') return `${d.organization}${d.dd ? ` · DD ${d.dd}` : ''} · ${d.operations.join(', ')} · ${lines}`;
    if (d.kind === 'call' || d.kind === 'dyncall') return `${d.mq ? 'MQ · ' : ''}${d.real.source ? `source ${d.real.source} · ` : ''}${lines}`;
    if (d.statement) return `${d.statement} · ${lines}`;
    return lines;
  }

  function rowHtml(d, v) {
    const locked = !!d.real.reason;
    const disabled = locked || v.busy;
    const real = v.real.has(d.id);
    const together = d.kind === 'file' && d.partners?.length ? ` Kept real together with ${d.partners.join(', ')} (one statement opens or closes them all).` : '';
    return `<div class="mk-row ${real ? 'real' : ''}" data-mk-id="${hk(d.id)}">
      <div><span class="mk-k">${h(KIND[d.kind] || d.kind)}</span><span class="mk-n">${h(d.name)}</span></div>
      <div class="mk-seg ${locked ? 'locked' : ''}" role="group" aria-label="${h(d.name)}" ${locked ? `title="${h(d.real.reason)}"` : ''}>
        <button type="button" data-mk-mock class="${real ? '' : 'on'}" aria-pressed="${real ? 'false' : 'true'}" ${disabled ? 'disabled' : ''}>Mock</button><button type="button" data-mk-real class="${real ? 'on' : ''}" aria-pressed="${real ? 'true' : 'false'}" ${disabled ? 'disabled' : ''}>Real</button></div>
      <div class="mk-d">${h(detail(d))}</div>
      ${locked ? `<div class="mk-why">Always mocked: ${h(d.real.reason)}</div>` : together ? `<div class="mk-why">${h(together.trim())}</div>` : ''}
    </div>`;
  }

  function resultHtml(v) {
    const r = v.result;
    if (!r) return '';
    if (r.error) return `<div class="mk-note mk-bad">${h(r.error)}</div>`;
    const msgs = (r.messages || []).length ? `<details><summary class="mk-note">What lu mock said (${r.messages.length})</summary><div class="mk-msgs">${h(r.messages.join('\n'))}</div></details>` : '';
    if (r.ok) {
      const data = (r.dataFiles || []).length ? `<br>Data for the real files: ${r.dataFiles.map((f) => `<code>${h(f)}</code>`).join(', ')}` : '';
      return `<div class="mk-ok" data-mk-done>Wrote ${h(String(r.testCases ?? 0))} test case${r.testCases === 1 ? '' : 's'} to <code>${h(r.cutFile || '')}</code>${data}<br><span class="mk-note">Ran <code>${h(r.command || '')}</code></span><br><span class="mk-note">Next: <code>${h(r.lint || 'lu mock lint')}</code>, then <code>lu mock run</code> where GnuCOBOL is installed.</span></div>${msgs}`;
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
    const unsupported = (v.list.unsupported || []).length ? `<div class="mk-note">No mock covers ${v.list.unsupported.length} statement${v.list.unsupported.length > 1 ? 's' : ''}: ${v.list.unsupported.map((u) => `${h(u.label)} (line ${h(String(u.line))})`).join(', ')}. Test cases reaching them are refused.</div>` : '';
    const sum = `${deps.length} dependenc${deps.length === 1 ? 'y' : 'ies'} · ${v.real.size} kept real · ${deps.length - v.real.size} mocked`;
    return `<p class="mk-intro">Everything is mocked unless you keep it real. ${realable.length ? `${realable.length} of these can run for real.` : 'None of these can run for real here.'}</p>
      ${problems}
      ${deps.length ? `<div class="mk-sum">${h(sum)}${realable.length ? ` · <button type="button" class="mk-link" data-mk-all ${v.busy ? 'disabled' : ''}>keep all real</button> · <button type="button" class="mk-link" data-mk-none ${v.busy ? 'disabled' : ''}>mock all</button>` : ''}</div><div class="mk-list">${deps.map((d) => rowHtml(d, v)).join('')}</div>` : '<div class="mk-note">The program has no boundary to mock.</div>'}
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

  async function load(el, p) {
    const v = viewOf(p);
    if (v.busy) return;
    v.busy = true; v.error = null; paint(el, p);
    const r = await post('/api/mock/dependencies', { program: p });
    v.busy = false;
    if (r.error || !Array.isArray(r.dependencies)) v.error = r.error || 'Listing the dependencies failed.';
    else { v.list = { ...r, dirs: bookDirs(p) }; v.real = new Set(); }
    paint(el, p);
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

  const developer = () => !window.ZL_MODE || window.ZL_MODE() === 'developer';

  SC.addPanelSection('item', (id) => {
    if (!developer()) return null;
    if (typeof id !== 'string' || !id.startsWith('f:') || !programs.has(id.slice(2))) return null;
    const p = id.slice(2);
    return {
      html: `<div class="sec" data-mk="${hk(p)}"><h3>Unit test with mocks</h3><div data-mk-body>${bodyHtml(p, viewOf(p))}</div></div>`,
      bind: (el) => { if (el) bind(el, p); },
    };
  });

  window.FloorplanMocks = { programs, views };
})();
