// lucille: the Datasets view. Pick a dataset (from the header menu, a program, a copybook or the
// Datasets part) to see the copybook that lays out its records, the record's byte map (every field
// placed, one tab per REDEFINES), and mock records generated from that layout. Data comes from
// graph.datasets (lucille.workspace.floorplan.datasets); generating needs `lu floorplan serve`.
(() => {
  const SC = window.Floorplan;
  if (!SC) return;
  const G = SC.graph;
  const datasets = (G.datasets || []).filter((d) => d && d.name);
  const imsNodes = (G.nodes || []).filter((n) => n && n.id.startsWith('ext.ims.'));
  const db2Nodes = (G.nodes || []).filter((n) => n && n.id.startsWith('ext.db2.'));
  const devres = (G.devres || []).filter((r) => r && r.name);
  if (!datasets.length && !imsNodes.length && !db2Nodes.length && !devres.length) return;
  const { h, hk } = SC;
  const SERVER = window.FLOORPLAN_SERVER;
  const canGenerate = !!(SERVER && SERVER.token && !SC.exported);

  const style = document.createElement('style');
  style.textContent = `
#ds-menu { position: fixed; width: 360px; max-height: min(70vh, 580px); overflow: auto; overscroll-behavior: contain; }
#ds-menu .ds-f { position: sticky; top: -6px; margin: -6px -6px 4px; padding: 10px 10px 6px; background: var(--menu-solid); z-index: 1; border-radius: 18px 18px 0 0; }
#ds-menu .ds-f input { width: 100%; height: 34px; border: 0; border-radius: 12px; padding: 0 12px; background: rgba(var(--ink), .06); color: var(--text); outline: none; }
#ds-menu .ds-r { display: block; width: 100%; text-align: left; border: 0; background: none; color: var(--text); padding: 9px 12px; border-radius: 12px; cursor: pointer; }
#ds-menu .ds-r:hover, #ds-menu .ds-r.on { background: rgba(var(--ink), .07); }
#ds-menu .ds-r b { font-weight: 500; display: block; font-family: var(--mono); font-size: 12.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
#ds-menu .ds-top { display: flex; align-items: center; gap: 6px; justify-content: space-between; }
#ds-menu .ds-top b { flex: 1; min-width: 0; }
#ds-menu .ds-tag { flex-shrink: 0; font-size: 10px; font-weight: 600; letter-spacing: .03em; padding: 1px 6px; border-radius: 999px; background: rgba(var(--ink), .08); color: var(--text-2); }
#ds-menu .ds-tag[data-t="Dataset"] { background: rgba(140, 170, 238, .16); color: var(--frappe-blue, #8caaee); }
#ds-menu .ds-tag[data-t="VSAM"] { background: rgba(186, 187, 241, .16); color: var(--frappe-lavender, #babbf1); }
#ds-menu .ds-tag[data-t="IMS"] { background: rgba(166, 209, 137, .16); color: var(--frappe-green, #a6d189); }
#ds-menu .ds-tag[data-t="DB2"] { background: rgba(229, 200, 144, .18); color: var(--frappe-yellow, #e5c890); }
#ds-menu .ds-pills { display: flex; gap: 4px; flex-wrap: wrap; margin-top: 6px; }
#ds-menu .ds-pill { border: 0; font: inherit; font-size: 11px; font-weight: 500; padding: 3px 8px; border-radius: 999px; background: rgba(var(--ink), .06); color: var(--text-2); cursor: pointer; }
#ds-menu .ds-pill.on { background: var(--accent); color: var(--on-text); }
#ds-menu .ds-r span { font-size: 11.5px; color: var(--text-3); display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
#ds-menu .ds-none { padding: 14px 12px; color: var(--text-3); font-size: 12.5px; }
.ds-tabs { display: flex; flex-wrap: wrap; gap: 6px; margin: 0 0 10px; }
.ds-tabs button { border: 0; border-radius: 999px; padding: 4px 10px; font: inherit; font-size: 11.5px; font-family: var(--mono); background: rgba(var(--ink), .05); color: var(--text-2); cursor: pointer; }
.ds-tabs button.on { background: var(--on); color: var(--on-text); }
.ds-src { margin: 0; max-height: 260px; overflow: auto; font-family: var(--mono); font-size: 11.5px; line-height: 1.55; background: rgba(var(--ink), .04); border-radius: 12px; padding: 10px 12px; white-space: pre; color: var(--text-2); }
.ds-bar { display: flex; height: 26px; border-radius: 8px; overflow: hidden; margin: 2px 0 4px; background: rgba(var(--ink), .05); }
.ds-bar span { min-width: 2px; border-right: 1px solid var(--bg, rgba(0,0,0,.25)); font-size: 10px; line-height: 26px; color: #fff; overflow: hidden; white-space: nowrap; text-overflow: clip; padding: 0 3px; cursor: default; }
.ds-scale { display: flex; justify-content: space-between; font-family: var(--mono); font-size: 10.5px; color: var(--text-4); margin-bottom: 10px; }
.ds-t { width: 100%; border-collapse: collapse; font-size: 11.5px; }
.ds-t th { text-align: left; font-weight: 500; color: var(--text-3); padding: 4px 6px; border-bottom: 1px solid rgba(var(--ink), .08); position: sticky; top: 0; background: var(--panel-solid, var(--menu-solid)); }
.ds-t td { padding: 3px 6px; border-bottom: 1px solid rgba(var(--ink), .05); font-family: var(--mono); color: var(--text-2); white-space: nowrap; }
.ds-t td.n { color: var(--text); }
.ds-t tr.f td { color: var(--text-4); }
.ds-wrap { max-height: 320px; overflow: auto; border-radius: 10px; }
.ds-sw { display: inline-block; width: 8px; height: 8px; border-radius: 2px; margin-right: 6px; vertical-align: 0; }
.ds-form { display: grid; grid-template-columns: auto 1fr; gap: 8px 10px; align-items: center; font-size: 12.5px; margin-bottom: 10px; }
.ds-form label { color: var(--text-3); }
.ds-form input[type=number], .ds-form select { height: 30px; border: 0; border-radius: 10px; padding: 0 10px; background: rgba(var(--ink), .06); color: var(--text); font: inherit; font-size: 12.5px; min-width: 0; }
.ds-note { font-size: 12px; color: var(--text-3); line-height: 1.5; margin: 6px 0; }
.ds-cmd { display: flex; gap: 6px; align-items: flex-start; }
.ds-cmd code { flex: 1; font-family: var(--mono); font-size: 11px; background: rgba(var(--ink), .05); border-radius: 10px; padding: 8px 10px; word-break: break-all; color: var(--text-2); }
.ds-out { margin-top: 10px; }
.ds-frow { display: flex; align-items: center; gap: 4px; }
.ds-frow > .row { flex: 1 1 auto; min-width: 0; }
.ds-code-ico { display: inline-flex; align-items: center; justify-content: center; width: 24px; height: 24px; padding: 0; border: 1px solid transparent; border-radius: 6px; background: transparent; color: var(--text-3); cursor: pointer; flex: none; }
.ds-code-ico:hover, .ds-code-ico:focus-visible { color: var(--accent, var(--frappe-lavender, #babbf1)); background: rgba(var(--ink), .08); border-color: rgba(var(--ink), .16); }
.ds-code-ico:focus-visible { outline: 2px solid var(--ring, var(--accent)); outline-offset: 1px; }
.ds-code-ico svg { width: 13px; height: 13px; }
.ds-inline-btn { border: 0; background: none; padding: 0 2px; border-radius: 4px; font-family: var(--mono); font-size: inherit; color: var(--accent, var(--frappe-lavender, #babbf1)); cursor: pointer; text-decoration: underline; text-underline-offset: 2px; }
.ds-inline-btn:hover { background: rgba(var(--ink), .07); }
.ds-inline-btn:focus-visible { outline: 2px solid var(--ring, var(--accent)); outline-offset: 1px; }
`;
  document.head.appendChild(style);

  function hasCodeViewer() {
    if (window.FLOORPLAN_FEATURES && typeof window.FLOORPLAN_FEATURES.codeViewer === 'boolean') {
      return window.FLOORPLAN_FEATURES.codeViewer;
    }
    return typeof window.ZL_OPEN_CODE === 'function';
  }
  const CODE_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>';
  const highlightCode = (text, lang) => {
    if (hasCodeViewer() && typeof window.ZL_CODE_VIEWER?.highlightText === 'function') {
      try {
        return window.ZL_CODE_VIEWER.highlightText(String(text ?? ''), lang || '');
      } catch { /* fall back to escaped text */ }
    }
    return h(text ?? '');
  };

  // ---------- data ----------
  const byName = new Map(datasets.map((d) => [d.name, d]));
  const byFile = new Map(); // program or copybook path -> datasets
  const books = new Set(); // copybook paths
  const note = (path, d) => { if (!byFile.has(path)) byFile.set(path, []); if (!byFile.get(path).includes(d)) byFile.get(path).push(d); };
  for (const d of datasets) {
    for (const p of [...d.readers, ...d.writers]) note(p, d);
    for (const l of d.layouts) if (l.source && l.source.member) { note(l.source.path, d); books.add(l.source.path); }
  }
  const withLayout = datasets.filter((d) => d.layouts.length).length;
  const CAT = { alphanumeric: '#4f8fd6', alphabetic: '#4f8fd6', numeric: '#2f9e72', numeric_edited: '#58b089', alphanumeric_edited: '#7a9fd1', national: '#8a6fd1', dbcs: '#8a6fd1', pointer: '#c07a2c', index: '#c07a2c', float: '#c0503a', boolean: '#9a8a3a' };
  const colorFor = (f) => f.filler ? '#8a8a8a' : (f.use && /COMP|BINARY|PACKED/i.test(f.use) ? (/3|PACKED/i.test(f.use) ? '#b8578f' : '#c07a2c') : (CAT[f.cat] || '#6b8fb3'));
  const typeOf = (f) => [f.pic ? 'PIC ' + f.pic : '', f.use || ''].filter(Boolean).join(' ') || (f.cat || '');
  const fileName = (p) => p.split('/').pop();
  const fileRow = (p, extra = '') => {
    const base = SC.exists('f:' + p)
      ? `<a class="row" data-sel="${hk('f:' + p)}"><span class="dot" style="background:${SC.colorOf(SC.info('f:' + p))}"></span><span class="rt"><div class="rn">${h(fileName(p))}</div><div class="rp">${h(p)}</div></span>${extra ? `<span class="rc">${h(extra)}</span>` : ''}</a>`
      : `<div class="row" style="cursor:default"><span class="dot" style="background:var(--text-4)"></span><span class="rt"><div class="rn">${h(fileName(p))}</div><div class="rp">${h(p)}</div></span></div>`;
    const codeBtn = hasCodeViewer() && p
      ? `<button type="button" class="ds-code-ico" data-ds-code="${hk(p)}" data-ds-line="1" data-ds-ctx="${hk(extra ? `${fileName(p)} · ${extra}` : fileName(p))}" title="View source of ${hk(p)}" aria-label="View source of ${hk(fileName(p))}">${CODE_ICON}</button>`
      : '';
    return codeBtn ? `<div class="ds-frow">${base}${codeBtn}</div>` : base;
  };

  // ---------- the dataset panel ----------
  const view = { d: null, layout: 0, record: 0, view: 0, out: null, busy: false };

  function showDataset(d, layout = 0) {
    closeMenu();
    Object.assign(view, { d, layout, record: 0, view: 0, out: null, busy: false });
    render();
  }

  function layoutSec(l) {
    const rec = l.records[view.record] || l.records[0];
    const v = rec.views[view.view] || rec.views[0];
    const tabs = (items, cur, attr) => items.length > 1 ? `<div class="ds-tabs">${items.map((t, i) => `<button ${attr}="${i}" class="${i === cur ? 'on' : ''}" title="${h(t.title || '')}">${h(t.label)}</button>`).join('')}</div>` : '';
    const recTabs = tabs(l.records.map((r) => ({ label: `01 ${r.name}`, title: `${r.length} bytes` })), view.record, 'data-ds-rec');
    const viewTabs = tabs(rec.views.map((x) => ({ label: x.redefines ? `${x.name.split('.').pop()} REDEFINES ${x.redefines}` : 'As declared', title: x.redefines ? `The record with ${x.name} read over bytes ${x.offset + 1} on` : 'The record as declared' })), view.view, 'data-ds-view');
    const total = Math.max(v.length, 1);
    const bar = v.fields.map((f) => `<span style="flex:${f.len} 0 0;background:${colorFor(f)}" title="${h(`${f.q || f.n}  ${typeOf(f)}  bytes ${f.off + 1}–${f.off + f.len}`)}">${f.len * 260 / total > 28 ? h(f.n) : ''}</span>`).join('');
    const rows = v.fields.map((f) => `<tr class="${f.filler ? 'f' : ''}"><td>${f.off + 1}</td><td>${f.len}</td><td>${f.lv}</td><td class="n"><span class="ds-sw" style="background:${colorFor(f)}"></span>${h(f.n)}${f.sub ? h(`(${f.sub.join(',')})`) : ''}</td><td>${h(typeOf(f))}</td></tr>`).join('');
    const redef = rec.redefines ? ` · ${rec.redefines} REDEFINES view${rec.redefines > 1 ? 's' : ''}${rec.moreViews ? ` (+${rec.moreViews} not listed)` : ''}` : '';
    return `<div class="sec"><h3>Record layout <span class="c">${rec.length} bytes${h(redef)}</span></h3>${recTabs}${viewTabs}
      <div class="ds-bar">${bar}</div><div class="ds-scale"><span>1</span><span>${v.length}</span></div>
      <div class="ds-wrap"><table class="ds-t"><thead><tr><th>Pos</th><th>Len</th><th>Lvl</th><th>Field</th><th>Type</th></tr></thead><tbody>${rows}</tbody></table></div>
      ${v.more ? `<div class="ds-note">+${v.more} more fields not listed.</div>` : ''}
      ${(rec.caveats || []).concat(l.notes || []).map((c) => `<div class="ds-note">${h(c)}</div>`).join('')}</div>`;
  }

  function sourceSec(l) {
    const s = l.source;
    const title = s.member ? `Copybook ${s.member}` : `Record written in the program (FD ${l.fd})`;
    const open = SC.exists('f:' + s.path) ? `<a class="row" data-sel="${hk('f:' + s.path)}"><span class="dot" style="background:var(--n-library)"></span><span class="rt"><div class="rn">${h(fileName(s.path))}</div><div class="rp">${h(s.path)}${s.member ? '' : ` · line ${s.line}`}</div></span><span class="rc">Show on map</span></a>` : '';
    const viewBtn = hasCodeViewer() && s.path ? `<button type="button" class="btn soft" style="height:26px;padding:0 10px;font-size:11.5px;margin-left:auto" data-ds-code="${hk(s.path)}" data-ds-line="${hk(String(s.line || 1))}" data-ds-ctx="${hk(title)}" data-ds-embed="1" title="Open full source of ${hk(s.path)}">View full source</button>` : '';
    return `<div class="sec"><h3${viewBtn ? ' style="display:flex;align-items:center;gap:8px"' : ''}>${h(title)}${viewBtn}</h3><div class="list">${open}</div><pre class="ds-src">${highlightCode(s.text, 'COBOL')}${s.more ? `\n… ${s.more} more lines` : ''}</pre></div>`;
  }

  function csvTable(csv) {
    const lines = (csv || '').trim().split(/\r?\n/).filter(Boolean);
    if (!lines.length) return '';
    const split = (line) => { const out = []; let cur = '', q = false; for (let i = 0; i < line.length; i++) { const c = line[i]; if (q) { if (c === '"' && line[i + 1] === '"') { cur += '"'; i++; } else if (c === '"') q = false; else cur += c; } else if (c === '"') q = true; else if (c === ',') { out.push(cur); cur = ''; } else cur += c; } out.push(cur); return out; };
    const [head, ...body] = lines.map(split);
    return `<div class="ds-wrap"><table class="ds-t"><thead><tr>${head.map((c) => `<th>${h(c)}</th>`).join('')}</tr></thead><tbody>${body.slice(0, 200).map((r) => `<tr>${r.map((c) => `<td>${h(c)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>${body.length > 200 ? `<div class="ds-note">Showing 200 of ${body.length} rows; download for all of them.</div>` : ''}`;
  }

  function mockSec(l) {
    const rec = l.records[view.record] || l.records[0];
    const v = rec.views[view.view] || rec.views[0];
    const through = v.redefines ? `${v.name.split('.').pop()} (REDEFINES ${v.redefines})` : '';
    const cmd = l.command.replace(/--record \S+/, '--record ' + rec.name) + (through ? ' --view ' + v.name : '');
    const form = canGenerate ? `<div class="ds-form">
        <label for="ds-rows">Records</label><input id="ds-rows" type="number" min="1" max="10000" value="${view.rows || 25}">
        <label for="ds-seed">Seed</label><input id="ds-seed" type="number" placeholder="random" value="${view.seed ?? ''}">
        <label for="ds-fmt">Format</label><select id="ds-fmt">${[['csv', 'Table (CSV)'], ['hex', 'Hex dump (EBCDIC)'], ['records', 'Record file (EBCDIC)'], ['records-ascii', 'Record file (ASCII)']].map(([k, t]) => `<option value="${k}" ${view.fmt === k ? 'selected' : ''}>${t}</option>`).join('')}</select>
      </div>
      ${rec.redefines ? `<div class="ds-note">${through ? `Generated through ${h(through)}: pick another view above to change it.` : 'Generated as declared: pick a REDEFINES view above to generate through it.'}</div>` : ''}
      <div class="actions"><button class="btn primary" data-ds-gen ${view.busy ? 'disabled' : ''}>${view.busy ? 'Generating…' : `Generate ${h(rec.name)} records`}</button></div>`
      : `<div class="ds-note">Generate more from the command line, or run <b>lu floorplan serve</b> to generate from this view:</div><div class="ds-cmd"><code>${h(cmd)}</code><button class="btn soft" data-ds-copy>Copy</button></div>`;
    let out = '';
    if (view.out?.error) out = `<div class="ds-note" style="color:var(--bad, #c0503a)">${h(view.out.error)}</div>`;
    else if (view.out?.text != null) out = `${view.out.format === 'csv' ? csvTable(view.out.text) : `<pre class="ds-src">${h(view.out.text.slice(0, 60000))}</pre>`}<div class="actions"><button class="btn soft" data-ds-dl>Download</button><span class="ds-note">Seed ${h(String(view.out.seed))}</span></div>`;
    else if (view.out?.base64) out = `<div class="ds-note">${view.out.length} bytes of records, ready.</div><div class="actions"><button class="btn soft" data-ds-dl>Download</button><span class="ds-note">Seed ${h(String(view.out.seed))}</span></div>`;
    const sample = !view.out && !through && l.sample?.csv && l.sample.record === rec.name ? `<div class="ds-note">A sample of ${h(l.sample.record)}:</div>${csvTable(l.sample.csv)}` : '';
    return `<div class="sec"><h3>Mock data</h3>${form}<div class="ds-out">${out || sample}</div></div>`;
  }

  function gdgSummaryLine(gdg) {
    const parts = [h('Generation data group')];
    if (gdg.limit != null) parts.push(h(`LIMIT ${gdg.limit}`));
    if (gdg.scratch) parts.push(h('SCRATCH'));
    else if (gdg.scratch === false) parts.push(h('NOSCRATCH'));
    if (gdg.empty) parts.push(h('EMPTY'));
    if (gdg.defined_in) {
      const lbl = fileName(gdg.defined_in).replace(/\.[^.]+$/, '');
      parts.push(hasCodeViewer()
        ? `defined in <button type="button" class="ds-inline-btn" data-ds-code="${hk(gdg.defined_in)}" data-ds-line="1" data-ds-ctx="${hk('GDG definition · ' + lbl)}" title="View source of ${hk(gdg.defined_in)}" aria-label="View source of ${hk(gdg.defined_in)}">${h(lbl)}</button>`
        : `defined in ${h(lbl)}`);
    }
    return `<p class="pd">${parts.join(' · ')}</p>`;
  }

  function gdgUsers(uses) {
    const byMember = new Map();
    for (const u of uses) {
      let item = byMember.get(u.member);
      if (!item) { item = { write: [], read: [], define: false }; byMember.set(u.member, item); }
      if (u.mode === 'define') { item.define = true; continue; }
      const label = u.generation || 'every generation';
      const bucket = u.mode === 'write' ? item.write : item.read;
      if (!bucket.includes(label)) bucket.push(label);
    }
    const rows = [];
    for (const [member, item] of byMember) {
      const parts = [];
      if (item.write.length) parts.push(`writes ${item.write.join(', ')}`);
      if (item.read.length) parts.push(`reads ${item.read.join(', ')}`);
      if (item.define && !parts.length) parts.push('defines it');
      rows.push(fileRow(member, parts.join('; ')));
    }
    return rows;
  }

  function render(preserveScroll = false) {
    const panel = preserveScroll && typeof document !== 'undefined' ? document.getElementById?.('panel') : null;
    const savedScrollTop = panel ? panel.scrollTop : null;
    const d = view.d;
    const l = d.layouts[view.layout];
    const head = `<div class="sec"><div class="ph"><span class="ico" style="--c:var(--n-data)">${SC.icon('data')}</span><span class="kindlabel">Dataset</span></div><h2 class="pt" style="font-family:var(--mono);font-size:17px;word-break:break-all">${h(d.name)}</h2>
      ${d.gdg ? gdgSummaryLine(d.gdg) : ''}
      <p class="pd">${l ? `Laid out by ${h(l.source.member ? 'copybook ' + l.source.member : 'FD ' + l.fd + ' in ' + fileName(l.program))}, as ${h(fileName(l.program))} reads it${l.dd ? ` through DD ${h(l.dd)}` : ''}.` : 'No COBOL program on the map describes its records, so there is no layout to show.'}</p>
      ${d.layouts.length > 1 ? `<div class="ds-tabs">${d.layouts.map((x, i) => `<button data-ds-lay="${i}" class="${i === view.layout ? 'on' : ''}">${h(fileName(x.program))} · ${h(x.fd)}</button>`).join('')}</div>` : ''}</div>`;
    const users = d.gdg && d.uses?.length
      ? gdgUsers(d.uses)
      : [...d.writers.map((p) => fileRow(p, 'writes')), ...d.readers.filter((p) => !d.writers.includes(p)).map((p) => fileRow(p, 'reads'))];
    const usersSec = users.length ? `<div class="sec"><h3>Used by <span class="c">${users.length}</span></h3><div class="list">${users.slice(0, 20).join('')}</div></div>` : '';
    const lin = window.ZL_LINEAGE_SUMMARY?.(d.name, 'dataset');
    const lineageSec = lin ? `<div class="sec"><h3>Data lineage</h3><p class="pd">${lin.inCount} upstream input${lin.inCount === 1 ? '' : 's'} · ${lin.outCount} downstream output${lin.outCount === 1 ? '' : 's'}.</p><div class="actions"><button class="btn soft" data-ds-lineage="${hk(d.name)}">Explore lineage →</button></div></div>` : '';
    const html = head + lineageSec + (l ? sourceSec(l) + layoutSec(l) + mockSec(l) : '') + usersSec;
    SC.showPanel(html, bind);
    if (panel && savedScrollTop !== null) {
      panel.scrollTop = savedScrollTop;
      if (typeof requestAnimationFrame === 'function') {
        requestAnimationFrame(() => { panel.scrollTop = savedScrollTop; });
      }
    }
  }

  function readForm(el) {
    const n = (sel) => el.querySelector(sel);
    if (!n('#ds-rows')) return;
    view.rows = Math.max(1, Math.min(10000, parseInt(n('#ds-rows').value, 10) || 25));
    const seed = n('#ds-seed').value.trim();
    view.seed = seed === '' ? null : parseInt(seed, 10);
    view.fmt = n('#ds-fmt').value;
  }

  async function generate(el) {
    readForm(el);
    const l = view.d.layouts[view.layout];
    const rec = l.records[view.record] || l.records[0];
    const ascii = view.fmt === 'records-ascii';
    const v = rec.views[view.view] || rec.views[0];
    const body = { dataset: view.d.name, program: l.program, fd: l.fd, record: rec.name, view: v.redefines ? v.name : null, rows: view.rows, seed: view.seed, format: ascii ? 'records' : view.fmt, charset: ascii ? 'ascii' : 'ebcdic' };
    view.busy = true; render(true);
    let r;
    try {
      r = await fetch('/api/mockdata', { method: 'POST', headers: { 'content-type': 'application/json', 'x-floorplan-token': SERVER.token }, body: JSON.stringify(body) }).then((x) => x.json());
    } catch { r = { error: 'Could not reach the map server.' }; }
    view.busy = false;
    view.out = r && (r.text != null || r.base64) ? r : { error: (r && r.error) || 'Generating failed.' };
    view.out.record = rec.name;
    render(true);
  }

  function download() {
    const o = view.out;
    if (!o) return;
    const base = `${view.d.name}.${o.record || 'records'}`;
    let blob, name;
    if (o.base64) {
      const raw = atob(o.base64), bytes = new Uint8Array(raw.length);
      for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
      blob = new Blob([bytes], { type: 'application/octet-stream' }); name = base + '.bin';
    } else { blob = new Blob([o.text], { type: o.format === 'csv' ? 'text/csv' : 'text/plain' }); name = base + (o.format === 'csv' ? '.csv' : '.hex.txt'); }
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob); a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 4000);
  }

  function bind(el) {
    const on = (sel, fn) => el.querySelectorAll(sel).forEach((b) => b.addEventListener('click', (ev) => { ev.preventDefault(); ev.stopPropagation(); fn(b); }));
    on('[data-ds-lay]', (b) => { readForm(el); Object.assign(view, { layout: +b.dataset.dsLay, record: 0, view: 0, out: null }); render(true); });
    on('[data-ds-rec]', (b) => { readForm(el); Object.assign(view, { record: +b.dataset.dsRec, view: 0, out: null }); render(true); });
    on('[data-ds-view]', (b) => { readForm(el); view.view = +b.dataset.dsView; view.out = null; render(true); });
    on('[data-ds-gen]', () => generate(el));
    on('[data-ds-dl]', download);
    on('[data-ds-copy]', (b) => SC.copy(b.previousElementSibling.textContent).then((ok) => { if (ok) b.textContent = 'Copied'; }));
    on('[data-ds]', (b) => showDataset(byName.get(b.dataset.ds)));
    on('[data-ds-lineage]', (b) => window.ZL_OPEN_LINEAGE?.(b.dataset.dsLineage, 'dataset'));
    on('[data-ds-code]', (b) => {
      const useEmbed = b.dataset.dsEmbed === '1';
      const l = useEmbed ? view.d?.layouts?.[view.layout] : null;
      const line = +b.dataset.dsLine || 1;
      const opts = {
        line,
        context: b.dataset.dsCtx || '',
        triggerEl: b,
      };
      if (useEmbed && l?.source?.text) {
        opts.embeddedText = l.source.text;
        opts.embeddedLine = l.source.line || 1;
      }
      window.ZL_OPEN_CODE?.(b.dataset.dsCode, opts);
    });
  }

  // ---------- header menu ----------
  const menu = document.createElement('div');
  menu.id = 'ds-menu';
  menu.className = 'menu glass';
  document.body.appendChild(menu);
  let btn = null;
  const sub = (d) => d.layouts.length ? `${d.layouts[0].source.member ? 'copybook ' + d.layouts[0].source.member : 'FD ' + d.layouts[0].fd} · ${d.layouts[0].records[0].length} bytes` : 'no record layout found';
  const VSAM_RE = /(?:^|\.)(?:VSAM|KSDS|ESDS|RRDS|LDS|AIX|PATH)(?:\.|$)/i;
  const resources = [
    ...datasets.map((d) => ({
      id: 'ds:' + d.name,
      name: d.name,
      tag: VSAM_RE.test(d.name) ? 'VSAM' : 'Dataset',
      sub: sub(d),
      go: () => showDataset(d),
    })),
    ...devres.map((r) => ({
      id: `n:dr.${r.kind}.${r.name}`,
      name: r.name,
      tag: r.kind === 'ims_segment' ? 'IMS' : 'DB2',
      sub: r.summary || (r.kind === 'ims_segment' ? 'IMS segment' : 'DB2 table'),
      go: () => { closeMenu(); SC.reveal(`n:dr.${r.kind}.${r.name}`); },
    })),
    ...imsNodes.filter((n) => !devres.some((r) => r.kind === 'ims_segment' && r.name === n.label)).map((n) => ({
      id: 'n:' + n.id,
      name: n.label,
      tag: 'IMS',
      sub: n.summary || 'IMS database / segment',
      go: () => { closeMenu(); SC.reveal('n:' + n.id); },
    })),
    ...db2Nodes.filter((n) => !devres.some((r) => r.kind === 'db2_table' && r.name === n.label)).map((n) => ({
      id: 'n:' + n.id,
      name: n.label,
      tag: 'DB2',
      sub: n.summary || 'DB2 table',
      go: () => { closeMenu(); SC.reveal('n:' + n.id); },
    })),
  ];
  const resById = new Map(resources.map((r) => [r.id, r]));
  const presentTags = ['Dataset', 'VSAM', 'IMS', 'DB2'].filter((t) => resources.some((r) => r.tag === t));
  let activeTag = '';

  function renderList(q = '') {
    const words = q.toLowerCase().split(/\s+/).filter(Boolean);
    const hit = (r) => (!activeTag || r.tag === activeTag) && (!words.length || words.every((w) => `${r.name} ${r.tag} ${r.sub}`.toLowerCase().includes(w)));
    const rows = resources.filter(hit).slice(0, 200);
    const list = menu.querySelector('.ds-l');
    list.innerHTML = rows.length
      ? rows.map((r) => `<button class="ds-r" data-dsm="${hk(r.id)}"><div class="ds-top"><b>${h(r.name)}</b><em class="ds-tag" data-t="${hk(r.tag)}" style="font-style:normal">${h(r.tag)}</em></div><span>${h(r.sub)}</span></button>`).join('')
      : `<div class="ds-none">No resource matches “${h(q || activeTag)}”.</div>`;
    list.querySelectorAll('[data-dsm]').forEach((b) => b.onclick = (ev) => { ev.stopPropagation(); resById.get(b.dataset.dsm)?.go(); });
    list.querySelector('.ds-r')?.classList.add('on');
  }
  function openMenu() {
    document.body.click();
    activeTag = '';
    const pills = presentTags.length
      ? `<div class="ds-pills"><button type="button" class="ds-pill on" data-tag="">All</button>${presentTags.map((t) => `<button type="button" class="ds-pill" data-tag="${hk(t)}">${h(t)}</button>`).join('')}</div>`
      : '';
    menu.innerHTML = `<div class="ds-f"><input id="ds-q" placeholder="Find a dataset, VSAM, IMS or DB2 resource…" spellcheck="false" autocomplete="off">${pills}</div><div class="ds-l"></div>`;
    renderList('');
    const input = menu.querySelector('#ds-q');
    input.oninput = () => renderList(input.value);
    menu.querySelectorAll('.ds-pill').forEach((p) => p.onclick = (ev) => {
      ev.stopPropagation();
      activeTag = p.dataset.tag || '';
      menu.querySelectorAll('.ds-pill').forEach((x) => x.classList.toggle('on', x === p));
      renderList(input.value);
    });
    input.onkeydown = (ev) => {
      const rows = [...menu.querySelectorAll('.ds-r')];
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
    menu.classList.add('open');
    input.focus();
  }
  function place() {
    const r = btn.getBoundingClientRect();
    const w = Math.min(360, innerWidth - 16);
    menu.style.top = r.bottom + 8 + 'px';
    menu.style.width = w + 'px';
    menu.style.right = Math.min(Math.max(8, innerWidth - r.right), innerWidth - 8 - w) + 'px';
  }
  function closeMenu() { menu.classList.remove('open'); }
  const isOpen = () => menu.classList.contains('open');
  btn = SC.addHeaderButton({ id: 'datasets-btn', label: 'Resources', icon: 'data', title: 'Pick a dataset, VSAM file, IMS segment or DB2 table', onClick: () => (isOpen() ? closeMenu() : openMenu()) });
  window.addEventListener('pointerdown', (ev) => { if (isOpen() && !menu.contains(ev.target) && !btn.contains(ev.target)) closeMenu(); }, true);
  window.addEventListener('keydown', (ev) => {
    if (!isOpen()) return;
    if (ev.key === 'Escape') { ev.stopImmediatePropagation(); ev.preventDefault(); closeMenu(); btn?.focus?.(); }
    else if (ev.target?.id !== 'ds-q') ev.stopPropagation();
  }, true);
  window.addEventListener('resize', () => { if (isOpen()) place(); });

  const devresById = new Map(devres.map((r) => [`n:dr.${r.kind}.${r.name}`, r]));
  const sqlColor = (t) => {
    const u = String(t || '').toUpperCase();
    if (/DEC|NUM|INT|FLOAT|DOUBLE/.test(u)) return '#2f9e72';
    if (/DATE|TIME/.test(u)) return '#8a6fd1';
    return '#4f8fd6';
  };
  const imsColor = (f) => f.key ? '#c07a2c' : f.filler ? '#8a8a8a' : '#2f9e72';
  function devresSchemaHTML(r) {
    const sc = r && r.schema;
    if (!sc) return '';
    const cvEnabled = hasCodeViewer();
    if (sc.kind === 'db2' && (sc.columns || []).length) {
      const cols = sc.columns;
      const total = Math.max(cols.reduce((s, c) => s + (c.len || 4), 0), 1);
      const bar = cols.map((c) => `<span style="flex:${c.len || 4} 0 0;background:${sqlColor(c.type)}" title="${h(`${c.n}  ${c.type}${c.pk ? ' · PRIMARY KEY' : ''}${c.nullable ? '' : ' · NOT NULL'}`)}">${(c.len || 4) * 260 / total > 26 ? h(c.n) : ''}</span>`).join('');
      const rows = cols.map((c) => `<tr><td>${c.pos}</td><td class="n"><span class="ds-sw" style="background:${sqlColor(c.type)}"></span>${h(c.n)}</td><td>${h(c.type)}</td><td>${c.pk ? 'PK' : c.nullable ? 'NULL' : 'NOT NULL'}</td></tr>`).join('');
      const pkNote = (sc.pk || []).length ? ` · PK: ${sc.pk.join(', ')}` : '';
      const ddlPath = sc.source || r.file || '';
      const ddlBtn = cvEnabled && ddlPath ? `<button type="button" class="btn soft" style="height:26px;padding:0 10px;font-size:11.5px;margin-left:auto" data-devres-code="${hk(ddlPath)}" data-devres-ctx="${hk('DB2 DDL · ' + r.name)}" title="Open full DDL source">View full source</button>` : '';
      return `<div class="sec"><h3>Table format <span class="c">${cols.length} columns${h(pkNote)}</span></h3>
        <div class="ds-bar">${bar}</div>
        <div class="ds-wrap"><table class="ds-t"><thead><tr><th>#</th><th>Column</th><th>Type</th><th>Key / Null</th></tr></thead><tbody>${rows}</tbody></table></div></div>`
        + (sc.text || (cvEnabled && ddlPath) ? `<div class="sec"><h3${ddlBtn ? ' style="display:flex;align-items:center;gap:8px"' : ''}>DDL definition${ddlBtn}</h3>${sc.text ? `<pre class="ds-src">${highlightCode(sc.text, 'SQL')}</pre>` : ''}</div>` : '');
    }
    if (sc.kind === 'ims') {
      const totalBytes = sc.bytes || (sc.fields || []).reduce((m, f) => Math.max(m, (f.off || 0) + (f.len || 0)), 0) || 1;
      const segs = [];
      let cur = 0;
      const sorted = (sc.fields || []).slice().sort((a, b) => (a.off || 0) - (b.off || 0));
      for (const f of sorted) {
        if ((f.off || 0) > cur) segs.push({ off: cur, len: f.off - cur, n: '(data)', type: 'Unmapped bytes', filler: true });
        segs.push(f);
        cur = Math.max(cur, (f.off || 0) + (f.len || 0));
      }
      if (cur < totalBytes) segs.push({ off: cur, len: totalBytes - cur, n: '(segment data)', type: 'Unkeyed segment bytes', filler: true });
      const bar = segs.map((f) => `<span style="flex:${Math.max(f.len || 1, 1)} 0 0;background:${imsColor(f)}" title="${h(`${f.n}  ${f.type}  bytes ${(f.off || 0) + 1}–${(f.off || 0) + (f.len || 0)}`)}">${(f.len || 1) * 260 / totalBytes > 28 ? h(f.n) : ''}</span>`).join('');
      const rows = segs.map((f) => `<tr class="${f.filler ? 'f' : ''}"><td>${(f.off || 0) + 1}</td><td>${f.len || ''}</td><td class="n"><span class="ds-sw" style="background:${imsColor(f)}"></span>${h(f.n)}${f.key ? (f.unique ? ' (SEQ, U)' : ' (SEQ)') : ''}</td><td>${h(f.type)}</td></tr>`).join('');
      const parentInfo = sc.parent ? ` · parent ${sc.parent}` : ' · root segment';
      const psbs = (sc.psbs || []).length
        ? `<div class="sec"><h3>PSB views <span class="c">${sc.psbs.length}</span></h3><div class="ds-wrap"><table class="ds-t"><thead><tr><th>PSB</th><th>PROCOPT</th><th>Sensitive fields</th></tr></thead><tbody>${sc.psbs.map((p) => `<tr><td class="n">${h(p.psb)}</td><td>${h(p.procopt || '—')}</td><td>${p.fields.length ? h(p.fields.map((x) => x.n).join(', ')) : 'All fields'}</td></tr>`).join('')}</tbody></table></div></div>`
        : '';
      const dbdPath = sc.source || r.file || '';
      const dbdBtn = cvEnabled && dbdPath ? `<button type="button" class="btn soft" style="height:26px;padding:0 10px;font-size:11.5px;margin-left:auto" data-devres-code="${hk(dbdPath)}" data-devres-ctx="${hk('IMS DBD · ' + r.name)}" title="Open full DBD source">View full source</button>` : '';
      return `<div class="sec"><h3>Segment format <span class="c">${totalBytes} bytes${h(parentInfo)}</span></h3>
        <div class="ds-bar">${bar}</div><div class="ds-scale"><span>1</span><span>${totalBytes}</span></div>
        <div class="ds-wrap"><table class="ds-t"><thead><tr><th>Pos</th><th>Len</th><th>Field</th><th>Type</th></tr></thead><tbody>${rows}</tbody></table></div></div>`
        + psbs
        + (sc.text || (cvEnabled && dbdPath) ? `<div class="sec"><h3${dbdBtn ? ' style="display:flex;align-items:center;gap:8px"' : ''}>DBD definition${dbdBtn}</h3>${sc.text ? `<pre class="ds-src">${highlightCode(sc.text, 'DBD')}</pre>` : ''}</div>` : '');
    }
    return '';
  }

  // ---------- sections on other panels ----------
  const dsRow = (d) => `<a class="row" data-ds="${h(d.name)}"><span class="dot" style="background:var(--n-data)"></span><span class="rt"><div class="rn" style="font-family:var(--mono);font-size:12.5px">${h(d.name)}</div><div class="rd">${h(sub(d))}</div></span></a>`;
  const bindDs = (el) => el?.querySelectorAll('[data-ds]').forEach((a) => a.addEventListener('click', (ev) => { ev.preventDefault(); showDataset(byName.get(a.dataset.ds)); }));
  SC.addPanelSection('item', (id) => {
    if (typeof id !== 'string') return null;
    if (devresById.has(id)) {
      const dr = devresById.get(id);
      const html = devresSchemaHTML(dr);
      return html ? {
        html,
        top: true,
        bind: (el) => el?.querySelectorAll('[data-devres-code]').forEach((b) => b.addEventListener('click', (ev) => {
          ev.preventDefault();
          ev.stopPropagation();
          window.ZL_OPEN_CODE?.(b.dataset.devresCode, {
            line: 1,
            context: b.dataset.devresCtx || '',
            embeddedText: dr?.schema?.text || '',
            embeddedLine: 1,
            triggerEl: b,
          });
        })),
      } : null;
    }
    let list = [];
    const node = id.startsWith('n:') ? G.nodes.find((n) => 'n:' + n.id === id) : null;
    if (id === 'n:ext.datasets') list = datasets;
    else if (node?.dataset && byName.has(node.dataset)) list = [byName.get(node.dataset)];
    else if (id.startsWith('f:')) list = byFile.get(id.slice(2)) || [];
    if (!list.length) return null;
    const title = id === 'n:ext.datasets' ? 'Datasets' : node?.dataset ? 'Its record layout' : books.has(id.slice(2)) ? 'Datasets it lays out' : 'Datasets it reads or writes';
    return { html: `<div class="sec"><h3>${h(title)} <span class="c">${list.length}</span></h3><div class="list">${list.slice(0, 12).map(dsRow).join('')}${list.length > 12 ? `<a class="row" data-ds-all><span class="rt"><div class="rd">+${list.length - 12} more: open the Datasets menu</div></span></a>` : ''}</div></div>`, bind: (el) => { bindDs(el); el?.querySelector('[data-ds-all]')?.addEventListener('click', (ev) => { ev.preventDefault(); ev.stopPropagation(); openMenu(); }); } };
  });
  SC.addPanelSection('overview', () => ({
    html: `<div class="sec"><h3>Datasets <span class="c">${datasets.length}</span></h3><div class="list"><a class="row" data-ds-open><span class="dot" style="background:var(--n-data)"></span><span class="rt"><div class="rn">Look at a dataset</div><div class="rd">${withLayout} with a record layout: see the copybook, every field's position, and generate mock records.</div></span></a></div></div>`,
    bind: (el) => el?.querySelector('[data-ds-open]')?.addEventListener('click', (ev) => { ev.preventDefault(); ev.stopPropagation(); openMenu(); }),
  }));

  window.FloorplanDatasets = { list: datasets, show: showDataset, openMenu };
})();
