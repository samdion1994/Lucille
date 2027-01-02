// lucille: Stitch shell Transactions view (CICS and IMS online entry points).
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;
  const {
    h,
    hk,
    PAGE_SIZE,
    ICONS,
    files,
    routes,
    screens,
    flowById,
    searchBoxHtml,
    bindSearchBox,
    updateSortHeaders,
    bindRowActivation,
    hasCodeViewer,
    openCode,
  } = S;

  // ---------- View: Transaction ----------
  const txState = { activeKind: 'all', query: '', page: 1, sortKey: null, sortDir: 'asc' };

  function renderTransaction() {
    const main = S.main;
    if (!main) return;

    const screenByFile = new Map(screens.map((s) => [s.file, s]));
    // a route's method says what it is: TRAN is a CICS transaction (graph.py),
    // whatever else its program's screen is tagged with
    const routeKind = (r, sc) => (r.m === 'TRAN' ? 'cics'
      : (r.m || '').toUpperCase().includes('IMS') || (sc?.tags || []).includes('IMS') ? 'ims' : 'cics');
    const imsRouteFiles = new Set(routes.filter((r) => routeKind(r, screenByFile.get(r.f)) === 'ims').map((r) => r.f).filter(Boolean));

    const buildTxItem = (r, sc) => {
      const prog = (r.f || '').split('/').pop().replace(/\.[^.]+$/, '');
      const kind = routeKind(r, sc);
      const flowId = sc?.journey || ('tran.' + r.p);
      const flow = flowById.get(flowId);

      // Count unique programs behind this transaction
      const progRefs = new Set();
      if (r.f) progRefs.add(r.f);
      if (sc?.behind) {
        for (const b of sc.behind) {
          if (b.id?.startsWith('f:') && (b.kind === 'screen' || b.kind === 'server')) progRefs.add(b.id.slice(2));
        }
      }
      if (flow?.steps) {
        for (const s of flow.steps) {
          if (s.ref?.startsWith('f:')) progRefs.add(s.ref.slice(2));
        }
      }

      // Derive tags (CICS, IMS, BMS, DB2, MQ, DATA)
      const tagSet = new Set(Array.isArray(sc?.tags) && sc.tags.length ? sc.tags : [kind.toUpperCase()]);
      const checkNode = (id) => {
        if (!id) return;
        if (id.includes('ext.db2.')) tagSet.add('DB2');
        else if (id.includes('ext.ims.')) tagSet.add('IMS');
        else if (id.includes('ext.mq.')) tagSet.add('MQ');
        else if (id.includes('ext.datasets.')) tagSet.add('DATA');
      };
      for (const b of sc?.behind || []) checkNode(b.id);
      for (const p of progRefs) for (const l of S.linksFrom('f:' + p)) checkNode(l.b);

      return {
        code: r.p || sc?.url || '—',
        desc: sc?.name || r.d || prog,
        prog,
        tags: [...tagSet],
        programs: progRefs.size,
        file: r.f || sc?.file || '',
        kind,
        flowId: flow ? flowId : '',
      };
    };

    const items = routes.map((r) => buildTxItem(r, screenByFile.get(r.f)));
    // Include IMS screens not already listed as an IMS entry (matches Metrics
    // Card 10); a CICS route for the same program does not stand in for it
    for (const s of screens) {
      if ((s.tags || []).includes('IMS') && s.file && !imsRouteFiles.has(s.file)) {
        items.push(buildTxItem({ p: s.url || s.name || 'IMS', f: s.file, m: 'IMS', d: s.description || s.name }, s));
      }
    }

    if (!['all', 'cics', 'ims'].includes(txState.activeKind)) txState.activeKind = 'all';
    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Transactions</h1>
            <p>CICS and IMS online entry points</p>
          </div>
          ${searchBoxHtml('zl-tx-search', 'Search transaction, program, or tag...', txState.query)}
        </header>
        <div class="zl-filter-bar" id="zl-tx-pills">
          <button type="button" class="zl-filter-pill ${txState.activeKind === 'all' ? 'active' : ''}" aria-pressed="${txState.activeKind === 'all' ? 'true' : 'false'}" data-kind="all">All (${items.length})</button>
          <button type="button" class="zl-filter-pill ${txState.activeKind === 'cics' ? 'active' : ''}" aria-pressed="${txState.activeKind === 'cics' ? 'true' : 'false'}" data-kind="cics">CICS Transactions (${items.filter((x) => x.kind === 'cics').length})</button>
          <button type="button" class="zl-filter-pill ${txState.activeKind === 'ims' ? 'active' : ''}" aria-pressed="${txState.activeKind === 'ims' ? 'true' : 'false'}" data-kind="ims">IMS Entry (${items.filter((x) => x.kind === 'ims').length})</button>
        </div>
        <div class="zl-table-scroll zl-tx-table">
          <div class="zl-table-hdr">
            <button type="button" class="zl-sort-btn zl-col-2" data-sort="code" aria-sort="none"><span>Entry Name</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-4" data-sort="desc" aria-sort="none"><span>Description</span>${ICONS.sort}</button>
            <div class="zl-col-2 zl-tx-hdr-hide">Tags</div>
            <button type="button" class="zl-sort-btn zl-col-2 right" data-sort="programs" aria-sort="none"><span>Programs</span>${ICONS.sort}</button>
            <div class="zl-col-2 zl-right zl-tx-hdr-hide">Action</div>
          </div>
          <div class="zl-table-body" id="zl-tx-body"></div>
        </div>
        <div class="zl-empty" id="zl-tx-empty" hidden>No transactions match your current filter.</div>
        <div class="zl-pager">
          <span id="zl-tx-count"></span>
          <div class="zl-pager-btns" id="zl-tx-pager-btns">
            <button type="button" id="zl-tx-prev">← Prev</button>
            <span id="zl-tx-page"></span>
            <button type="button" id="zl-tx-next">Next →</button>
          </div>
        </div>
      </div>
    `;
    const body = document.getElementById('zl-tx-body');
    const empty = document.getElementById('zl-tx-empty');
    const countEl = document.getElementById('zl-tx-count');
    const pageEl = document.getElementById('zl-tx-page');
    const pagerBtns = document.getElementById('zl-tx-pager-btns');
    const prevBtn = document.getElementById('zl-tx-prev');
    const nextBtn = document.getElementById('zl-tx-next');
    const activateTxRow = (el) => {
      if (el.dataset.flow) S.playInMap(el.dataset.flow);
      else S.openInMap('f:' + el.dataset.file);
    };
    function draw() {
      const q = txState.query.trim().toLowerCase();
      let list = items.filter((r) => (txState.activeKind === 'all' || r.kind === txState.activeKind)
        && (!q || r.code.toLowerCase().includes(q) || r.desc.toLowerCase().includes(q) || r.prog.toLowerCase().includes(q) || r.tags.some((t) => t.toLowerCase().includes(q))));
      if (txState.sortKey) {
        const k = txState.sortKey;
        list = list.slice().sort((a, b) => {
          const cmp = k === 'programs' ? a.programs - b.programs : String(a[k]).localeCompare(String(b[k]));
          return txState.sortDir === 'asc' ? cmp : -cmp;
        });
      }
      updateSortHeaders(main, txState.sortKey, txState.sortDir);
      const total = list.length;
      const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
      if (txState.page > pages) txState.page = pages;
      const start = (txState.page - 1) * PAGE_SIZE;
      const slice = list.slice(start, start + PAGE_SIZE);
      empty.hidden = total > 0;
      const cvEnabled = hasCodeViewer();
      body.innerHTML = slice.map((r, i) => {
        const mapTip = r.flowId ? 'Trace flow in map' : 'Open in map';
        const fInfo = files.find((x) => x.p === r.file);
        const seqIcon = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="6" y1="4" x2="6" y2="20"/><line x1="18" y1="4" x2="18" y2="20"/><path d="M6 8h11m-3-3 3 3-3 3"/><path d="M18 16H7m3-3-3 3 3 3"/></svg>';
        const seqBtn = cvEnabled
          ? `<button type="button" class="zl-icon-btn zl-seq-icon-btn" data-tx-seq="${i}" title="${hk('Open sequence diagram for ' + r.code)}" aria-label="${hk('Open sequence diagram for ' + r.code)}">${seqIcon}</button>`
          : '';
        const inspectBtn = fInfo
          ? `<button type="button" class="zl-icon-btn" data-tx-inspect="${i}" title="${hk('Inspect ' + (r.prog || r.file))}" aria-label="${hk('Inspect ' + (r.prog || r.file))}">${ICONS.search}</button>`
          : `<button type="button" class="zl-icon-btn" disabled title="Program details unavailable" aria-label="Program details unavailable">${ICONS.search}</button>`;
        const codeBtn = cvEnabled
          ? (r.file
            ? `<button type="button" class="zl-icon-btn" data-tx-code="${i}" title="${hk('View source of ' + r.file)}" aria-label="${hk('View source of ' + (r.prog || r.code))}">${ICONS.code}</button>`
            : `<button type="button" class="zl-icon-btn" disabled title="Source path unavailable" aria-label="Source path unavailable">${ICONS.code}</button>`)
          : '';
        return `
        <div class="zl-row" tabindex="0" role="button" data-flow="${hk(r.flowId)}" data-file="${hk(r.file)}" title="${hk(r.code)} (${hk(r.prog || r.file)}) — Click to ${r.flowId ? 'trace flow' : 'open in map'}">
          <div class="zl-col-2 zl-tx-code"><span class="zl-badge zl-badge-trunc" title="${hk(r.code)}">${h(r.code)}</span></div>
          <div class="zl-col-4 zl-tx-desc">
            <div class="zl-cell-title zl-trunc" title="${hk(r.desc)}">${h(r.desc)}</div>
            ${r.prog && r.prog !== r.desc ? `<div class="zl-cell-sub zl-trunc" title="${hk(r.file)}">${h(r.prog)}</div>` : ''}
          </div>
          <div class="zl-col-2 zl-tx-tags" style="display:flex;gap:4px;flex-wrap:wrap;">
            ${r.tags.map((t) => `<span class="zl-badge ${t === 'DB2' || t === 'BMS' ? 'blue' : t === 'IMS' ? 'green' : t === 'MQ' ? 'peach' : 'muted'}">${h(t)}</span>`).join('') || '<span class="zl-cell-muted">—</span>'}
          </div>
          <div class="zl-col-2 zl-right zl-mono zl-cell-muted zl-tx-progs">${r.programs} ${r.programs === 1 ? 'program' : 'programs'}</div>
          <div class="zl-col-2 zl-right zl-tx-acts">
            <div class="zl-icon-actions">
              ${seqBtn}
              <button type="button" class="zl-icon-btn" data-tx-map="${i}" title="${hk(mapTip)}" aria-label="${hk(mapTip)}">${ICONS.map}</button>
              ${inspectBtn}
              ${codeBtn}
            </div>
          </div>
        </div>
      `;
      }).join('');
      bindRowActivation(body, '.zl-row', activateTxRow);
      body.querySelectorAll('[data-tx-seq]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.txSeq];
          if (!r || typeof window.ZL_OPEN_SEQUENCE !== 'function') return;
          window.ZL_OPEN_SEQUENCE({
            tran: r.code || r.name || '',
            path: r.file || '',
            name: r.code || r.prog || r.desc || '',
            kind: r.kind || 'cics',
            triggerEl: btn,
          });
        });
      });
      body.querySelectorAll('[data-tx-map]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.txMap];
          if (!r) return;
          if (r.flowId) S.playInMap(r.flowId);
          else S.openInMap('f:' + r.file);
        });
      });
      body.querySelectorAll('[data-tx-code]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.txCode];
          if (r && r.file) openCode(r.file, { label: r.prog || r.code, context: `Transaction · ${r.code}`, triggerEl: btn });
        });
      });
      body.querySelectorAll('[data-tx-inspect]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.txInspect];
          const f = r && files.find((x) => x.p === r.file);
          if (!f) return;
          S.setView?.('programs', { skipRender: true, skipPush: true });
          S.renderProgramDetail?.(
            {
              path: f.p,
              name: f.name || f.p.split('/').pop(),
              lang: (f.l || f.kind || '').toUpperCase(),
              desc: f.d || '',
              loc: f.loc || 0,
            },
            () => S.setView?.('transaction', { replace: true }),
            'Back to Transactions',
          );
        });
      });
      countEl.textContent = total ? `Showing ${start + 1}–${Math.min(start + PAGE_SIZE, total)} of ${total} transactions` : '0 transactions';
      pageEl.textContent = `Page ${txState.page} of ${pages}`;
      pagerBtns.hidden = pages <= 1;
      prevBtn.disabled = txState.page <= 1;
      nextBtn.disabled = txState.page >= pages;
    }
    bindSearchBox('zl-tx-search', (val) => { txState.query = val; txState.page = 1; draw(); });
    main.querySelectorAll('#zl-tx-pills .zl-filter-pill').forEach((b) => {
      b.addEventListener('click', () => {
        txState.activeKind = b.dataset.kind;
        txState.page = 1;
        main.querySelectorAll('#zl-tx-pills .zl-filter-pill').forEach((x) => {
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
        txState.sortDir = txState.sortKey === k && txState.sortDir === 'asc' ? 'desc' : 'asc';
        txState.sortKey = k;
        txState.page = 1;
        draw();
      });
    });
    prevBtn.addEventListener('click', () => { if (txState.page > 1) { txState.page--; draw(); } });
    nextBtn.addEventListener('click', () => { if (!nextBtn.disabled) { txState.page++; draw(); } });
    S.bindListKeyNav?.(main, {
      rowSelector: '.zl-row',
      onActivate: activateTxRow,
      onPrevPage: () => { if (txState.page > 1) { txState.page--; draw(); } },
      onNextPage: () => { if (!nextBtn.disabled) { txState.page++; draw(); } },
    });
    draw();
  }

  S.registerView('transaction', renderTransaction);
})();
