// lucille: Programs table and Program Detail views.
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;
  const {
    SC,
    G,
    h,
    hk,
    PAGE_SIZE,
    ICONS,
    files,
    links,
    codeMap,
    searchBoxHtml,
    bindSearchBox,
    formatLangLabel,
    updateSortHeaders,
    bindRowActivation,
    editorHref,
    openInMap,
  } = S;

  // ---------- View: Programs & Program Detail ----------
  const progState = { activeLang: 'ALL', query: '', page: 1, sortKey: null, sortDir: 'asc' };

  function renderProgramDetail(prog, returnFn, backLabel = 'Back to Programs') {
    const main = S.main;
    if (!main) return;
    const code = codeMap[prog.path] || {};
    const calls = code.calls || [];
    const copies = code.copies || [];
    const dataRefs = code.data || [];
    const rulesRaw = (G.rules || {})[prog.path];
    const rules = Array.isArray(rulesRaw) ? rulesRaw : (rulesRaw?.rules || []);
    const hot = (G.architect?.hot || []).find((x) => x.ref === 'f:' + prog.path);
    const fileByPath = new Map(files.map((f) => [f.p, f]));
    const inCrud = (G.crud?.members || []).some((m) => m.ref === 'f:' + prog.path || m.name === prog.name);
    const fmtLines = (arr) => (Array.isArray(arr) && arr.length ? `${arr.length === 1 ? 'Line' : 'Lines'} ${arr.join(', ')}` : '');
    const humanizeIdent = (s) => s
      .replace(/\b(?:WS|WK|LS|FD|IO|EIB|SQL|DFH|CICS)-([A-Z0-9-]+)\b/g, '$1')
      .replace(/\b([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+)\b/g, (m) => m.split('-').map((w) => w.charAt(0) + w.slice(1).toLowerCase()).join(' '));
    const formatRule = (r) => {
      if (Array.isArray(r)) {
        let text = String(r[0] || '');
        const kind = String(r[1] || '').toLowerCase();
        const line = r[2];
        const origin = r[3];
        const para = r[4] ? String(r[4]) : '';
        const member = r[5] ? String(r[5]) : '';
        if (origin === 'code') {
          text = humanizeIdent(text.replace(/^(?:Checks|Calculates)\s+/i, ''));
        }
        const isCalc = kind === 'calculation';
        const locParts = [];
        if (member) locParts.push(member);
        if (para) locParts.push(para);
        if (line != null && line !== '') locParts.push('L' + line);
        return {
          badge: isCalc ? 'CALC' : 'CHECK',
          badgeCls: isCalc ? 'green' : 'blue',
          text: text || '—',
          loc: locParts.join(' · '),
        };
      }
      if (typeof r === 'string') {
        return { badge: 'RULE', badgeCls: 'muted', text: r, loc: '' };
      }
      if (r && typeof r === 'object') {
        const kind = String(r.kind || '').toLowerCase();
        const isCalc = kind === 'calculation' || kind === 'calc';
        const badge = kind ? (isCalc ? 'CALC' : 'CHECK') : 'RULE';
        const badgeCls = kind ? (isCalc ? 'green' : 'blue') : 'muted';
        const text = String(r.summary || r.rule || r.text || '');
        const locParts = [];
        if (r.member) locParts.push(String(r.member));
        if (r.paragraph) locParts.push(String(r.paragraph));
        if (r.line != null && r.line !== '') locParts.push('L' + r.line);
        return { badge, badgeCls, text: text || JSON.stringify(r), loc: locParts.join(' · ') };
      }
      return { badge: 'RULE', badgeCls: 'muted', text: String(r ?? ''), loc: '' };
    };

    main.innerHTML = `
      <div class="zl-page">
        <div class="zl-detail-actions">
          <button type="button" class="zl-back-btn" id="zl-prog-back">← ${h(backLabel)}</button>
          <div class="zl-detail-actions-right">
            <button type="button" class="zl-back-btn" id="zl-prog-impact">Impact →</button>
            ${inCrud ? '<button type="button" class="zl-back-btn" id="zl-prog-crud">CRUD →</button>' : ''}
            ${SC.exists('f:' + prog.path) ? `<button type="button" class="zl-back-btn" id="zl-prog-map">Open in map →</button>` : ''}
          </div>
        </div>
        <header class="zl-page-hdr">
          <div>
            <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:6px;">
              <h1 class="zl-mono">${h(prog.name)}</h1>
              <span class="zl-badge ${prog.lang === 'COBOL' ? '' : 'blue'}">${h(formatLangLabel(prog.lang))}</span>
              ${hot?.cc ? `<span class="zl-badge peach">CC ${h(hot.cc)}</span>` : ''}
            </div>
            <p>${h(prog.desc)}</p>
            <p class="zl-mono" style="font-size:12px;color:var(--frappe-subtext0);margin-top:4px;">${h(prog.path)} · ${prog.loc.toLocaleString()} LOC</p>
          </div>
        </header>

        ${calls.length ? `
          <div class="zl-detail-sec">
            <h2>Calls (${calls.length})</h2>
            <div class="zl-table-scroll zl-table-compact">
              <div class="zl-table-body">
                ${calls.map((c) => {
                  const name = Array.isArray(c) ? c[0] : (c.name || c.target || '');
                  const lineTxt = Array.isArray(c) ? fmtLines(c[1]) : '';
                  const target = Array.isArray(c) ? (c[2] || '') : '';
                  const via = Array.isArray(c) ? (c[3] || '') : '';
                  const exists = !!(target && fileByPath.has(target));
                  return `<div class="zl-row ${exists ? 'zl-prog-call' : 'zl-row-static'}" ${exists ? `tabindex="0" role="button" data-target="${hk(target)}"` : ''}>
                    <div class="zl-col-4 zl-mono zl-cell-title">${h(name)}</div>
                    <div class="zl-col-3">${via ? `<span class="zl-badge blue">${h(via)}</span>` : '<span class="zl-badge muted">CALL</span>'}</div>
                    <div class="zl-col-3 zl-mono zl-cell-muted">${lineTxt ? h(lineTxt) : '—'}</div>
                    <div class="zl-col-2 zl-right zl-mono zl-cell-muted">${exists ? 'Inspect →' : 'External'}</div>
                  </div>`;
                }).join('')}
              </div>
            </div>
          </div>
        ` : ''}

        ${copies.length ? `
          <div class="zl-detail-sec">
            <h2>Copybooks (${copies.length})</h2>
            <div class="zl-table-scroll zl-table-compact">
              <div class="zl-table-body">
                ${copies.map((c) => {
                  const name = Array.isArray(c) ? c[0] : (c.name || '');
                  const lineTxt = Array.isArray(c) ? fmtLines(c[1]) : '';
                  const target = Array.isArray(c) ? (c[2] || '') : '';
                  const exists = !!(target && fileByPath.has(target));
                  return `<div class="zl-row ${exists ? 'zl-prog-call' : 'zl-row-static'}" ${exists ? `tabindex="0" role="button" data-target="${hk(target)}"` : ''}>
                    <div class="zl-col-4 zl-mono zl-cell-title">${h(name)}</div>
                    <div class="zl-col-3"><span class="zl-badge blue">Copybook</span></div>
                    <div class="zl-col-3 zl-mono zl-cell-muted">${lineTxt ? h(lineTxt) : '—'}</div>
                    <div class="zl-col-2 zl-right zl-mono zl-cell-muted">${exists ? 'Inspect →' : 'IBM / External'}</div>
                  </div>`;
                }).join('')}
              </div>
            </div>
          </div>
        ` : ''}

        ${dataRefs.length ? `
          <div class="zl-detail-sec">
            <h2>Data Accessed (${dataRefs.length})</h2>
            <div class="zl-table-scroll zl-table-compact">
              <div class="zl-table-body">
                ${dataRefs.map((d) => {
                  const name = Array.isArray(d) ? d[0] : (d.name || '');
                  const kind = Array.isArray(d) ? d[1] : '';
                  const access = Array.isArray(d) ? d[2] : '';
                  const lineTxt = Array.isArray(d) ? fmtLines(d[3]) : '';
                  return `<div class="zl-row zl-row-static">
                    <div class="zl-col-4 zl-mono zl-cell-title zl-trunc">${h(name)}</div>
                    <div class="zl-col-3"><span class="zl-badge ${access.includes('write') ? 'peach' : 'green'}">${h(access || kind)}</span></div>
                    <div class="zl-col-5 zl-right zl-mono zl-cell-muted">${lineTxt ? h(lineTxt) : h(kind)}</div>
                  </div>`;
                }).join('')}
              </div>
            </div>
          </div>
        ` : ''}

        ${rules.length ? `
          <div class="zl-detail-sec">
            <h2>Extracted Business Rules (${rules.length})</h2>
            <div class="zl-table-body">
              ${rules.slice(0, 20).map((r) => {
                const it = formatRule(r);
                return `
                <div class="zl-row zl-row-static zl-rule-row">
                  <div class="zl-col-2"><span class="zl-badge ${it.badgeCls}">${h(it.badge)}</span></div>
                  <div class="${it.loc ? 'zl-col-7' : 'zl-col-10'} zl-cell-title" style="font-weight:400;line-height:1.45;overflow-wrap:anywhere;">${h(it.text)}</div>
                  ${it.loc ? `<div class="zl-col-3 zl-right zl-mono zl-cell-muted zl-trunc" title="${hk(it.loc)}">${h(it.loc)}</div>` : ''}
                </div>
              `;
              }).join('')}
            </div>
          </div>
        ` : ''}

        ${(!calls.length && !copies.length && !dataRefs.length && !rules.length) ? '<div class="zl-empty">No call, copybook, data, or business rule details recorded for this member.</div>' : ''}
      </div>
    `;

    document.getElementById('zl-prog-back').addEventListener('click', () => (returnFn || renderPrograms)());
    document.getElementById('zl-prog-impact')?.addEventListener('click', () => window.ZL_OPEN_IMPACT?.('f:' + prog.path));
    document.getElementById('zl-prog-crud')?.addEventListener('click', () => window.ZL_OPEN_CRUD?.(prog.name));
    document.getElementById('zl-prog-map')?.addEventListener('click', () => openInMap('f:' + prog.path));
    bindRowActivation(main, '.zl-prog-call[data-target]', (el) => {
      const t = el.dataset.target;
      const f = fileByPath.get(t);
      if (!f) return;
      renderProgramDetail({ path: f.p, name: f.name || f.p.split('/').pop(), lang: (f.l || f.kind || '').toUpperCase(), desc: f.d || '', loc: f.loc || 0 }, returnFn || renderPrograms, backLabel);
    });
  }

  function renderPrograms() {
    const main = S.main;
    if (!main) return;
    const langOf = (f) => {
      const k = (f.l || f.k || f.lang || '').toUpperCase();
      if (f.kind === 'copybook' || k === 'COPYBOOK' || /\.(cpy|copy)$/i.test(f.p || '')) return 'COPYBOOK';
      if (k === 'BMS' || /\.bms$/i.test(f.p || '')) return 'BMS';
      if (k === 'COBOL' || /\.(cbl|cob)$/i.test(f.p || '')) return 'COBOL';
      if (k === 'ASM' || k === 'HLASM' || /\.(asm|s)$/i.test(f.p || '')) return 'ASM';
      if (k === 'REXX' || /\.rexx?$/i.test(f.p || '')) return 'REXX';
      if (k === 'PLI' || k === 'PL/I' || /\.(pli|pl1)$/i.test(f.p || '')) return 'PL/I';
      if (k === 'JCL' || /\.(jcl|proc)$/i.test(f.p || '')) return 'JCL';
      return k || 'OTHER';
    };
    // Deduplicate outgoing call edges (l.k === 'call') against code.calls
    const callTargetsByFile = new Map();
    const normTarget = (raw) => {
      const s = String(raw || '').replace(/^f:/, '').split('/').pop().replace(/\.[^.]+$/, '');
      return s.toUpperCase();
    };
    for (const l of links) {
      if (l.k === 'call' && l.a && l.b) {
        if (!callTargetsByFile.has(l.a)) callTargetsByFile.set(l.a, new Set());
        if (Array.isArray(l.names) && l.names.length) {
          for (const nm of l.names) callTargetsByFile.get(l.a).add(normTarget(nm));
        } else {
          callTargetsByFile.get(l.a).add(normTarget(l.b));
        }
      }
    }
    const rows = files.map((f) => {
      const lang = langOf(f);
      const code = codeMap[f.p] || {};
      const callSet = new Set(callTargetsByFile.get('f:' + f.p) || []);
      for (const c of code.calls || []) {
        const nm = Array.isArray(c) ? c[0] : (typeof c === 'object' && c ? (c.name || c.target) : c);
        if (nm) callSet.add(normTarget(nm));
      }
      return {
        path: f.p,
        name: f.name || (f.p || '').split('/').pop(),
        lang,
        desc: f.d || `${formatLangLabel(lang)} member`,
        loc: f.loc || 0,
        calls: callSet.size,
      };
    });
    const counts = new Map([['ALL', rows.length]]);
    for (const r of rows) counts.set(r.lang, (counts.get(r.lang) || 0) + 1);
    const langs = ['ALL', ...[...counts.keys()].filter((k) => k !== 'ALL')];

    let { activeLang, query, page, sortKey, sortDir } = progState;
    if (!langs.includes(activeLang)) { activeLang = 'ALL'; progState.activeLang = 'ALL'; }

    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Programs</h1>
            <p>COBOL, JCL, ASM, REXX, PL/I, BMS and Copybooks</p>
          </div>
          ${searchBoxHtml('zl-prog-search', 'Search program, path, or summary...')}
        </header>
        <div class="zl-filter-bar" id="zl-prog-pills">
          ${langs.map((l) => `<button type="button" class="zl-filter-pill ${l === activeLang ? 'active' : ''}" aria-pressed="${l === activeLang ? 'true' : 'false'}" data-lang="${hk(l)}">${h(formatLangLabel(l, true))} (${counts.get(l)})</button>`).join('')}
        </div>
        <div class="zl-table-scroll">
          <div class="zl-table-hdr">
            <button type="button" class="zl-sort-btn zl-col-2" data-sort="name" aria-sort="none"><span>Program</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-2" data-sort="lang" aria-sort="none"><span>Language</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-4" data-sort="desc" aria-sort="none"><span>Description</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-1 right" data-sort="loc" aria-sort="none"><span>LOC</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-1 right" data-sort="calls" aria-sort="none"><span>Calls</span>${ICONS.sort}</button>
            <div class="zl-col-2 zl-right">Action</div>
          </div>
          <div class="zl-table-body" id="zl-prog-body"></div>
        </div>
        <div class="zl-empty" id="zl-prog-empty" hidden>No programs match your current filter.</div>
        <div class="zl-pager" id="zl-prog-pager">
          <span id="zl-prog-count"></span>
          <div class="zl-pager-btns" id="zl-prog-pager-btns">
            <button type="button" id="zl-prog-prev">← Prev</button>
            <span id="zl-prog-page"></span>
            <button type="button" id="zl-prog-next">Next →</button>
          </div>
        </div>
      </div>
    `;

    const body = document.getElementById('zl-prog-body');
    const empty = document.getElementById('zl-prog-empty');
    const countEl = document.getElementById('zl-prog-count');
    const pageEl = document.getElementById('zl-prog-page');
    const pagerBtns = document.getElementById('zl-prog-pager-btns');
    const prevBtn = document.getElementById('zl-prog-prev');
    const nextBtn = document.getElementById('zl-prog-next');

    function draw() {
      const q = query.trim().toLowerCase();
      let list = rows.filter((r) => (activeLang === 'ALL' || r.lang === activeLang)
        && (!q || r.name.toLowerCase().includes(q) || r.desc.toLowerCase().includes(q) || r.path.toLowerCase().includes(q)));
      if (sortKey) {
        list = list.slice().sort((a, b) => {
          const cmp = (sortKey === 'loc' || sortKey === 'calls')
            ? a[sortKey] - b[sortKey]
            : String(a[sortKey]).localeCompare(String(b[sortKey]));
          return sortDir === 'asc' ? cmp : -cmp;
        });
      }
      updateSortHeaders(main, sortKey, sortDir);
      const total = list.length;
      const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
      if (page > pages) page = pages;
      const start = (page - 1) * PAGE_SIZE;
      const slice = list.slice(start, start + PAGE_SIZE);

      empty.hidden = total > 0;
      body.innerHTML = slice.map((r, i) => {
        const vsUrl = editorHref(r.path);
        const vsBtn = vsUrl
          ? `<a class="zl-icon-btn" href="${hk(vsUrl)}" data-prog-vs="${i}" title="${hk('Open ' + r.path + ' in VS Code')}" aria-label="${hk('Open ' + r.path + ' in VS Code')}">${ICONS.code}</a>`
          : `<button type="button" class="zl-icon-btn" disabled title="Source path unavailable" aria-label="Source path unavailable">${ICONS.code}</button>`;
        const hasMap = SC.exists('f:' + r.path);
        const mapBtn = hasMap
          ? `<button type="button" class="zl-icon-btn" data-prog-map="${i}" title="View in map" aria-label="View in map">${ICONS.map}</button>`
          : `<button type="button" class="zl-icon-btn" disabled title="Not on map" aria-label="Not on map">${ICONS.map}</button>`;
        return `
        <div class="zl-row" tabindex="0" role="button" data-pidx="${i}" data-path="${hk(r.path)}" title="${hk(r.name)} (${hk(r.path)}) — Click to inspect details">
          <div class="zl-col-2 zl-mono zl-cell-title zl-trunc" title="${hk(r.path)}">${h(r.name)}</div>
          <div class="zl-col-2"><span class="zl-badge ${r.lang === 'COBOL' ? '' : r.lang === 'COPYBOOK' || r.lang === 'BMS' ? 'blue' : 'muted'}">${h(formatLangLabel(r.lang))}</span></div>
          <div class="zl-col-4 zl-cell-muted zl-trunc" title="${hk(r.desc)}">${h(r.desc)}</div>
          <div class="zl-col-1 zl-right zl-mono zl-cell-muted">${r.loc.toLocaleString()}</div>
          <div class="zl-col-1 zl-right zl-mono zl-cell-muted">${r.calls}</div>
          <div class="zl-col-2 zl-right">
            <div class="zl-icon-actions">
              ${mapBtn}
              <button type="button" class="zl-icon-btn" disabled data-prog-test="${i}" title="Coming soon" aria-label="Test (Coming soon)">${ICONS.flask}</button>
              ${vsBtn}
            </div>
          </div>
        </div>
      `;
      }).join('');
      bindRowActivation(body, '.zl-row', (el) => renderProgramDetail(slice[+el.dataset.pidx], renderPrograms));
      body.querySelectorAll('[data-prog-map]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.progMap];
          if (r) openInMap('f:' + r.path);
        });
      });
      body.querySelectorAll('[data-prog-vs]').forEach((lnk) => {
        lnk.addEventListener('click', (ev) => {
          ev.stopPropagation();
        });
      });
      body.querySelectorAll('[data-prog-test]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
        });
      });
      countEl.textContent = total ? `Showing ${start + 1}–${Math.min(start + PAGE_SIZE, total)} of ${total} programs` : '0 programs';
      pageEl.textContent = `Page ${page} of ${pages}`;
      pagerBtns.hidden = pages <= 1;
      prevBtn.disabled = page <= 1;
      nextBtn.disabled = page >= pages;
    }

    const syncProgState = () => Object.assign(progState, { activeLang, query, page, sortKey, sortDir });
    const progSearchEl = document.getElementById('zl-prog-search');
    if (progSearchEl && query) progSearchEl.value = query;
    bindSearchBox('zl-prog-search', (val) => { query = val; page = 1; syncProgState(); draw(); });
    main.querySelectorAll('#zl-prog-pills .zl-filter-pill').forEach((b) => {
      const isAct = b.dataset.lang === activeLang;
      b.classList.toggle('active', isAct);
      b.setAttribute('aria-pressed', String(isAct));
      b.addEventListener('click', () => {
        activeLang = b.dataset.lang;
        page = 1;
        syncProgState();
        main.querySelectorAll('#zl-prog-pills .zl-filter-pill').forEach((x) => {
          const on = x === b;
          x.classList.toggle('active', on);
          x.setAttribute('aria-pressed', String(on));
        });
        draw();
      });
    });
    main.querySelectorAll('.zl-sort-btn').forEach((b) => {
      b.addEventListener('click', () => {
        const k = b.dataset.sort;
        sortDir = sortKey === k && sortDir === 'asc' ? 'desc' : 'asc';
        sortKey = k;
        page = 1;
        syncProgState();
        draw();
      });
    });
    prevBtn.addEventListener('click', () => { if (page > 1) { page--; syncProgState(); draw(); } });
    nextBtn.addEventListener('click', () => { page++; syncProgState(); draw(); });
    draw();
  }

  S.renderProgramDetail = renderProgramDetail;
  S.registerView('programs', renderPrograms);
})();
