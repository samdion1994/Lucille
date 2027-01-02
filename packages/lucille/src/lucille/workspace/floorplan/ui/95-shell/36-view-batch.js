// lucille: Stitch shell Batch view (JCL job flows and scheduled chains).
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
    searchBoxHtml,
    bindSearchBox,
    updateSortHeaders,
    bindRowActivation,
    hasCodeViewer,
    openCode,
  } = S;

  // ---------- View: Batch ----------
  const batchState = { activeKind: 'all', query: '', page: 1, sortKey: null, sortDir: 'asc' };

  function renderBatch() {
    const main = S.main;
    if (!main) return;

    const fileByPath = new Map(files.map((f) => [f.p, f]));
    const batchFlows = S.getDeduplicatedBatchFlows();
    const items = batchFlows.map((f) => {
      const steps = f.steps || [];
      const jclRef = f.about ? 'f:' + f.about : (steps[0]?.ref || '');
      const jclFile = jclRef.startsWith('f:') ? fileByPath.get(jclRef.slice(2)) : null;

      // Unique programs executed in this flow (non-JCL files in steps)
      const progRefs = new Set();
      for (const s of steps) {
        if (!s.ref || !s.ref.startsWith('f:')) continue;
        const p = s.ref.slice(2);
        const info = fileByPath.get(p);
        const isJcl = info ? (info.kind === 'job' || (info.l || '').toUpperCase() === 'JCL') : /\.(jcl|proc)$/i.test(p);
        if (!isJcl) progRefs.add(p);
      }

      // Derive subsystem/resource tags (DB2, IMS, MQ, CICS, DATA) from flow data & links
      const tagSet = new Set();
      const checkNode = (id) => {
        if (!id) return;
        if (id.includes('ext.db2.')) tagSet.add('DB2');
        else if (id.includes('ext.ims.')) tagSet.add('IMS');
        else if (id.includes('ext.mq.')) tagSet.add('MQ');
        else if (id.includes('ext.cics.')) tagSet.add('CICS');
        else if (id.includes('ext.datasets.')) tagSet.add('DATA');
      };
      for (const d of f.data || []) checkNode(d);
      const sources = new Set([jclRef, ...[...progRefs].map((p) => 'f:' + p)]);
      for (const src of sources) if (src) for (const l of S.linksFrom(src)) checkNode(l.b);

      const tags = [...tagSet];
      const desc = (jclFile && jclFile.d) || f.title || f.description || '';
      return {
        id: f.id,
        job: f.id.replace(/^(all\.)?(job|chain)\./, ''),
        desc,
        tags,
        steps: steps.length,
        programs: progRefs.size,
        kind: f.id.startsWith('chain.') ? 'chain' : 'job',
        file: jclFile?.p || '',
      };
    });
    if (!['all', 'job', 'chain'].includes(batchState.activeKind)) batchState.activeKind = 'all';

    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Batch</h1>
            <p>JCL job flows and scheduled chains</p>
          </div>
          ${searchBoxHtml('zl-batch-search', 'Search job, tag, or description...', batchState.query)}
        </header>
        <div class="zl-filter-bar" id="zl-batch-pills">
          <button type="button" class="zl-filter-pill ${batchState.activeKind === 'all' ? 'active' : ''}" aria-pressed="${batchState.activeKind === 'all' ? 'true' : 'false'}" data-kind="all">All (${items.length})</button>
          <button type="button" class="zl-filter-pill ${batchState.activeKind === 'job' ? 'active' : ''}" aria-pressed="${batchState.activeKind === 'job' ? 'true' : 'false'}" data-kind="job">Jobs (${items.filter((x) => x.kind === 'job').length})</button>
          <button type="button" class="zl-filter-pill ${batchState.activeKind === 'chain' ? 'active' : ''}" aria-pressed="${batchState.activeKind === 'chain' ? 'true' : 'false'}" data-kind="chain">Chains (${items.filter((x) => x.kind === 'chain').length})</button>
        </div>
        <div class="zl-table-scroll">
          <div class="zl-table-hdr">
            <button type="button" class="zl-sort-btn zl-col-2" data-sort="job" aria-sort="none"><span>Entry Name</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-4" data-sort="desc" aria-sort="none"><span>Description</span>${ICONS.sort}</button>
            <div class="zl-col-2">Tags</div>
            <button type="button" class="zl-sort-btn zl-col-2 right" data-sort="programs" aria-sort="none"><span>Steps · Progs</span>${ICONS.sort}</button>
            <div class="zl-col-2 zl-right">Action</div>
          </div>
          <div class="zl-table-body" id="zl-batch-body"></div>
        </div>
        <div class="zl-empty" id="zl-batch-empty" hidden>No batch flows match your current filter.</div>
        <div class="zl-pager">
          <span id="zl-batch-count"></span>
          <div class="zl-pager-btns" id="zl-batch-pager-btns">
            <button type="button" id="zl-batch-prev">← Prev</button>
            <span id="zl-batch-page"></span>
            <button type="button" id="zl-batch-next">Next →</button>
          </div>
        </div>
      </div>
    `;
    const body = document.getElementById('zl-batch-body');
    const empty = document.getElementById('zl-batch-empty');
    const countEl = document.getElementById('zl-batch-count');
    const pageEl = document.getElementById('zl-batch-page');
    const pagerBtns = document.getElementById('zl-batch-pager-btns');
    const prevBtn = document.getElementById('zl-batch-prev');
    const nextBtn = document.getElementById('zl-batch-next');
    const activateBatchRow = (el) => S.playInMap(el.dataset.flow);

    function draw() {
      const q = batchState.query.trim().toLowerCase();
      let list = items.filter((r) => (batchState.activeKind === 'all' || r.kind === batchState.activeKind)
        && (!q || r.job.toLowerCase().includes(q) || r.desc.toLowerCase().includes(q) || r.tags.some((t) => t.toLowerCase().includes(q))));
      if (batchState.sortKey) {
        const k = batchState.sortKey;
        list = list.slice().sort((a, b) => {
          const cmp = k === 'programs'
            ? (a.programs - b.programs) || (a.steps - b.steps)
            : String(a[k]).localeCompare(String(b[k]));
          return batchState.sortDir === 'asc' ? cmp : -cmp;
        });
      }
      updateSortHeaders(main, batchState.sortKey, batchState.sortDir);
      const total = list.length;
      const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
      if (batchState.page > pages) batchState.page = pages;
      const start = (batchState.page - 1) * PAGE_SIZE;
      const slice = list.slice(start, start + PAGE_SIZE);
      empty.hidden = total > 0;
      const cvEnabled = hasCodeViewer();
      body.innerHTML = slice.map((r, i) => {
        const fInfo = r.file ? fileByPath.get(r.file) : null;
        const seqIcon = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="6" y1="4" x2="6" y2="20"/><line x1="18" y1="4" x2="18" y2="20"/><path d="M6 8h11m-3-3 3 3-3 3"/><path d="M18 16H7m3-3-3 3 3 3"/></svg>';
        const seqBtn = cvEnabled
          ? `<button type="button" class="zl-icon-btn zl-seq-icon-btn" data-batch-seq="${i}" title="${hk('Open sequence diagram for ' + r.job)}" aria-label="${hk('Open sequence diagram for ' + r.job)}">${seqIcon}</button>`
          : '';
        const inspectBtn = fInfo
          ? `<button type="button" class="zl-icon-btn" data-batch-inspect="${i}" title="${hk('Inspect ' + r.job)}" aria-label="${hk('Inspect ' + r.job)}">${ICONS.search}</button>`
          : `<button type="button" class="zl-icon-btn" disabled title="Job details unavailable" aria-label="Job details unavailable">${ICONS.search}</button>`;
        const codeBtn = cvEnabled
          ? (r.file
            ? `<button type="button" class="zl-icon-btn" data-batch-code="${i}" title="${hk('View source of ' + r.file)}" aria-label="${hk('View source of ' + r.job)}">${ICONS.code}</button>`
            : `<button type="button" class="zl-icon-btn" disabled title="Source path unavailable" aria-label="Source path unavailable">${ICONS.code}</button>`)
          : '';
        return `
        <div class="zl-row" tabindex="0" role="button" data-flow="${hk(r.id)}" title="${hk(r.job)} — ${r.steps} steps, ${r.programs} programs">
          <div class="zl-col-2"><span class="zl-badge zl-badge-trunc" title="${hk(r.job)}">${h(r.job)}</span></div>
          <div class="zl-col-4 zl-cell-title zl-trunc" title="${hk(r.desc)}">${h(r.desc)}</div>
          <div class="zl-col-2" style="display:flex;gap:4px;flex-wrap:wrap;">
            ${r.tags.map((t) => `<span class="zl-badge ${t === 'DB2' ? 'blue' : t === 'IMS' ? 'green' : t === 'MQ' ? 'peach' : 'muted'}">${h(t)}</span>`).join('') || '<span class="zl-cell-muted">—</span>'}
          </div>
          <div class="zl-col-2 zl-right zl-mono zl-cell-muted">${r.steps} ${r.steps === 1 ? 'step' : 'steps'} · ${r.programs} ${r.programs === 1 ? 'prog' : 'progs'}</div>
          <div class="zl-col-2 zl-right">
            <div class="zl-icon-actions">
              ${seqBtn}
              <button type="button" class="zl-icon-btn" data-batch-map="${i}" title="Trace flow in map" aria-label="Trace flow in map">${ICONS.map}</button>
              ${inspectBtn}
              ${codeBtn}
            </div>
          </div>
        </div>
      `;
      }).join('');
      bindRowActivation(body, '.zl-row', activateBatchRow);
      body.querySelectorAll('[data-batch-seq]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.batchSeq];
          if (!r || typeof window.ZL_OPEN_SEQUENCE !== 'function') return;
          window.ZL_OPEN_SEQUENCE({
            job: r.id || r.job,
            path: r.file || '',
            name: r.job || r.id,
            kind: r.kind || 'job',
            triggerEl: btn,
          });
        });
      });
      body.querySelectorAll('[data-batch-map]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.batchMap];
          if (r) S.playInMap(r.id);
        });
      });
      body.querySelectorAll('[data-batch-code]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.batchCode];
          if (r && r.file) openCode(r.file, { label: r.job, context: `Batch · ${r.job}`, triggerEl: btn });
        });
      });
      body.querySelectorAll('[data-batch-inspect]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.batchInspect];
          const f = r && r.file ? fileByPath.get(r.file) : null;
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
            () => S.setView?.('batch', { replace: true }),
            'Back to Batch',
          );
        });
      });
      countEl.textContent = total ? `Showing ${start + 1}–${Math.min(start + PAGE_SIZE, total)} of ${total} flows` : '0 flows';
      pageEl.textContent = `Page ${batchState.page} of ${pages}`;
      pagerBtns.hidden = pages <= 1;
      prevBtn.disabled = batchState.page <= 1;
      nextBtn.disabled = batchState.page >= pages;
    }
    bindSearchBox('zl-batch-search', (val) => { batchState.query = val; batchState.page = 1; draw(); });
    main.querySelectorAll('#zl-batch-pills .zl-filter-pill').forEach((b) => {
      b.addEventListener('click', () => {
        batchState.activeKind = b.dataset.kind;
        batchState.page = 1;
        main.querySelectorAll('#zl-batch-pills .zl-filter-pill').forEach((x) => {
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
        batchState.sortDir = batchState.sortKey === k && batchState.sortDir === 'asc' ? 'desc' : 'asc';
        batchState.sortKey = k;
        batchState.page = 1;
        draw();
      });
    });
    prevBtn.addEventListener('click', () => { if (batchState.page > 1) { batchState.page--; draw(); } });
    nextBtn.addEventListener('click', () => { if (!nextBtn.disabled) { batchState.page++; draw(); } });
    S.bindListKeyNav?.(main, {
      rowSelector: '.zl-row',
      onActivate: activateBatchRow,
      onPrevPage: () => { if (batchState.page > 1) { batchState.page--; draw(); } },
      onNextPage: () => { if (!nextBtn.disabled) { batchState.page++; draw(); } },
    });
    draw();
  }

  S.registerView('batch', renderBatch);
})();
