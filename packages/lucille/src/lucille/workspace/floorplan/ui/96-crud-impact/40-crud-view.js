// lucille: CRUD matrix view, sticky column resize, and job/dataset table renderers.
(() => {
  'use strict';
  const C = window.ZL_CRUD;
  if (!C) return;
  const {
    SC,
    h,
    crud,
    LETTERS,
    letterChips,
    storeTypeLabel,
    typeBadgeHtml,
    headers,
    filteredModel,
    stepLabel,
    breakDots,
    procPathFor,
    procTagHtml,
    renderCellTd,
    codeBtnHtml,
    progHtml,
    csv,
  } = C;

  const cssEscape = (val) => (window.ZL_UTIL?.cssEscape
    ? window.ZL_UTIL.cssEscape(val)
    : (typeof CSS !== 'undefined' && CSS.escape ? CSS.escape(val) : String(val ?? '').replace(/["\\]/g, '\\$&')));

  // ---------- shell view state & column sizing ----------
  const crudState = C.crudState || {
    query: '', kind: 'all', rows: 'all', axis: 'job', risk: 'all', procs: 'hide',
    widths: {}, rowPage: 1, colPage: 1,
  };
  C.crudState = crudState;

  // the pinned columns of each orientation, in order, with their default
  // widths; a dragged header's width replaces its default (crudState.widths)
  const PINS = {
    job: [['job', 108], ['proc', 74], ['step', 80], ['prog', 88], ['dd', 74]],
    dataset: [['ds', 220], ['type', 104]],
  };

  // one page of the matrix: at most this many columns and rows are drawn
  const MAX_COLS = 80;
  const ROWS_PER_PAGE = 100;
  const CHUNK_THRESHOLD = 80;
  const CHUNK_BATCH = 40;

  function widthCss() {
    const rules = [];
    for (const pins of Object.values(PINS)) {
      let left = 0;
      for (const [key, dflt] of pins) {
        const w = crudState.widths[key] || dflt;
        rules.push(`.zl-crud-pin-${key} { left:${left}px; width:${w}px; min-width:${w}px; max-width:${w}px; }`);
        left += w;
      }
    }
    for (const [key, w] of Object.entries(crudState.widths)) {
      if (key.startsWith('c:')) {
        const sel = `.zl-crud-table th[data-col="${key.slice(2)}"]`;
        rules.push(`${sel} { width:${w}px; min-width:${w}px; max-width:${w}px; }`);
      }
    }
    return rules.join('\n');
  }

  function applyWidths() {
    let el = document.getElementById ? document.getElementById('zl-crud-widths') : null;
    if (!el) {
      el = document.createElement('style');
      el.id = 'zl-crud-widths';
      document.head.appendChild(el);
    }
    el.textContent = widthCss();
  }

  const grip = (key) => `<span class="zl-col-grip" data-grip="${key}" title="Drag to resize"></span>`;

  // drag a header's right edge: its column (pinned or not) takes the width
  function startResize(ev, key, th, gripEl = null) {
    if (ev.pointerType === 'mouse' && ev.button !== 0) return;
    if (!ev.pointerType && ev.button && ev.button !== 0) return;
    ev.preventDefault();
    ev.stopPropagation();
    const startX = ev.clientX;
    const startW = th.getBoundingClientRect().width;
    const pid = typeof ev.pointerId === 'number' ? ev.pointerId : null;
    const usePointer = pid !== null && typeof gripEl?.setPointerCapture === 'function';
    if (usePointer) {
      try { gripEl.setPointerCapture(pid); } catch { /* ignore capture errors */ }
    }
    gripEl?.classList?.add?.('is-resizing');
    let pendingW = null;
    let rafId = 0;
    const flush = () => {
      rafId = 0;
      if (pendingW !== null) {
        crudState.widths[key] = pendingW;
        pendingW = null;
        applyWidths();
      }
    };
    const move = (e) => {
      if (usePointer && typeof e.pointerId === 'number' && e.pointerId !== pid) return;
      pendingW = Math.max(40, Math.round(startW + e.clientX - startX));
      if (typeof requestAnimationFrame === 'function') {
        if (!rafId) rafId = requestAnimationFrame(flush);
      } else {
        flush();
      }
    };
    const up = (e) => {
      if (usePointer && e && typeof e.pointerId === 'number' && e.pointerId !== pid) return;
      if (rafId && typeof cancelAnimationFrame === 'function') {
        cancelAnimationFrame(rafId);
        rafId = 0;
      }
      flush();
      gripEl?.classList?.remove?.('is-resizing');
      if (usePointer) {
        try { gripEl.releasePointerCapture?.(pid); } catch { /* already released */ }
        gripEl?.removeEventListener?.('pointermove', move);
        gripEl?.removeEventListener?.('pointerup', up);
        gripEl?.removeEventListener?.('pointercancel', up);
      }
      document.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', up);
      window.removeEventListener('pointercancel', up);
      document.removeEventListener('mousemove', move);
      window.removeEventListener('mouseup', up);
      window.removeEventListener('blur', up);
    };
    if (usePointer) {
      gripEl.addEventListener('pointermove', move);
      gripEl.addEventListener('pointerup', up);
      gripEl.addEventListener('pointercancel', up);
      document.addEventListener('pointermove', move);
      window.addEventListener('pointerup', up);
      window.addEventListener('pointercancel', up);
    } else {
      document.addEventListener('mousemove', move);
      window.addEventListener('mouseup', up);
    }
    window.addEventListener('blur', up);
  }

  // how many rows from each row on belong to the same step (its PROC, Step
  // and Program cells span them)
  function stepRuns(rows) {
    const spans = rows.map(() => 0);
    for (let i = 0; i < rows.length;) {
      let j = i + 1;
      while (j < rows.length && rows[j].stepKey === rows[i].stepKey) j += 1;
      spans[i] = j - i;
      i = j;
    }
    return spans;
  }

  // the [group, row] pairs of a page, grouped again by member; a step cut
  // by the page break shows its PROC, Step and Program cells on both pages
  function regroup(pairs) {
    const out = [];
    for (const [g, r] of pairs) {
      const last = out[out.length - 1];
      if (last && last.member === g.member) last.rows.push(r);
      else out.push({ ...g, rows: [r] });
    }
    return out;
  }

  function hasCodeViewer() {
    if (window.FLOORPLAN_FEATURES && typeof window.FLOORPLAN_FEATURES.codeViewer === 'boolean') {
      return window.FLOORPLAN_FEATURES.codeViewer;
    }
    return typeof window.ZL_OPEN_CODE === 'function';
  }

  function packHtmlChunks(items, firstLimit, batchLimit) {
    const chunks = [];
    let buf = '';
    let count = 0;
    let limit = firstLimit;
    for (const it of items) {
      buf += it.html;
      count += it.rows;
      if (count >= limit) {
        chunks.push(buf);
        buf = '';
        count = 0;
        limit = batchLimit;
      }
    }
    if (buf) chunks.push(buf);
    return chunks;
  }

  function renderJobFocusedTable(groups, stores, api) {
    const showCode = hasCodeViewer();
    const cols = api.pageOf(stores.length, crudState.colPage, MAX_COLS);
    crudState.colPage = cols.page;
    const shown = stores.slice(cols.start, cols.end);
    const visible = new Set(shown);
    const heads = headers(shown);
    const flat = [];
    let memberTotal = 0;
    let stepTotal = 0;
    for (const g of groups) {
      const rows = g.rows.filter((r) => [...r.cells.keys()].some((s) => visible.has(s)));
      if (rows.length) {
        memberTotal += 1;
        stepTotal += new Set(rows.map((r) => r.stepKey)).size;
        for (const r of rows) flat.push([g, r]);
      }
    }
    const pg = api.pageOf(flat.length, crudState.rowPage, ROWS_PER_PAGE);
    crudState.rowPage = pg.page;
    const pageFlat = flat.slice(pg.start, pg.end);
    const shownGroups = regroup(pageFlat);
    const colHead = shown.map((s) => {
      const st = crud.stores[s];
      const t = storeTypeLabel(st);
      const tip = `${st.name} (${t || st.kind}): click for the impact of a change`;
      return `<th class="zl-crud-col" scope="col" data-col="${s}"><button type="button" class="zl-crud-btn" data-store="${s}" title="${SC.hk(tip)}">${h(heads.get(s))}</button>${grip(`c:${s}`)}</th>`;
    }).join('');
    const typeHead = shown.map((s) => `<th class="zl-crud-type-hdr">${typeBadgeHtml(crud.stores[s])}</th>`).join('');
    const groupBlocks = shownGroups.map((g) => {
      const spans = stepRuns(g.rows);
      const html = g.rows.map((r, idx) => {
        const groupCls = idx === 0 ? ' class="zl-crud-group-start"' : '';
        const kindTag = g.kind === 'proc' ? 'PROC' : (g.kind === 'job' ? 'job' : '');
        const jobTd = idx === 0
          ? `<th class="zl-crud-job-cell zl-crud-pin-job" rowspan="${g.rows.length}" scope="rowgroup"><button type="button" class="zl-crud-btn" data-member="${g.member}" title="${SC.hk(g.ref.slice(2))}: click for the impact of a change">${h(g.name)}${kindTag ? `<span class="zl-crud-kind-tag">${kindTag}</span>` : ''}</button>${codeBtnHtml(g.ref, g.name, `CRUD · ${g.name}`)}</th>`
          : '';
        const span = spans[idx];
        const rs = span > 1 ? ` rowspan="${span}"` : '';
        const procPath = (showCode && r.proc) ? procPathFor(r.proc) : '';
        const procCell = r.proc
          ? (procPath
            ? `<button type="button" class="zl-crud-btn" data-crud-code="${SC.hk(procPath)}" data-crud-label="${SC.hk(r.proc)}" data-crud-ctx="${SC.hk(`PROC · ${r.proc}`)}" title="View PROC ${SC.hk(procPath)}" aria-label="View PROC ${SC.hk(r.proc)}">${h(r.proc)}</button>`
            : h(r.proc))
          : '<span class="zl-cell-muted">—</span>';
        const stepTds = span
          ? `<th class="zl-crud-step-cell zl-crud-pin-proc"${rs} title="${SC.hk(r.proc ? `PROC ${r.proc}` : 'no PROC')}">${procCell}</th>`
            + `<th class="zl-crud-step-cell zl-crud-pin-step" scope="row"${rs} title="${SC.hk(stepLabel(r) || '—')}">${h(stepLabel(r) || '—')}</th>`
            + `<th class="zl-crud-prog-cell zl-crud-pin-prog"${rs}>${progHtml(r)}</th>`
          : '';
        const ddTd = `<th class="zl-crud-dd-cell zl-crud-pin-dd" title="${SC.hk(r.dd ? `DD ${r.dd}` : 'no DD: tables, segments, control cards')}">${r.dd ? h(r.dd) : '<span class="zl-cell-muted">—</span>'}</th>`;
        const cells = shown.map((s) => renderCellTd(g, r, s, r.cells.get(s))).join('');
        return `<tr${groupCls}>${jobTd}${stepTds}${ddTd}${cells}</tr>`;
      }).join('');
      return { html, rows: g.rows.length };
    });
    const body = groupBlocks.map((b) => b.html).join('');
    const corner = (key, label) => `<th class="zl-crud-corner zl-crud-pin-${key}" scope="col">${label}${grip(key)}</th>`;
    const headHtml = `<thead><tr>${corner('job', 'Job / Member')}${corner('proc', 'PROC')}${corner('step', 'Step')}${corner('prog', 'Program')}${corner('dd', 'DD')}${colHead}</tr><tr><th class="zl-crud-subhdr zl-crud-pin-job" colspan="5" scope="row">Dataset type</th>${typeHead}</tr></thead>`;
    const bodyChunks = pageFlat.length > CHUNK_THRESHOLD ? packHtmlChunks(groupBlocks, CHUNK_THRESHOLD, CHUNK_BATCH) : [];
    return {
      empty: !flat.length,
      rowCount: pageFlat.length,
      countText: `${memberTotal} ${memberTotal === 1 ? 'member' : 'members'} · ${stepTotal} ${stepTotal === 1 ? 'step' : 'steps'} · ${stores.length} stores${cols.pages > 1 ? ` (stores ${cols.start + 1}–${cols.end} in this view)` : ''}`,
      colPager: api.pagerHtml('zl-crud-cols', cols, stores.length, 'stores (columns)'),
      rowPager: api.pagerHtml('zl-crud-rows', pg, flat.length, 'rows'),
      shellHtml: `<table class="zl-crud-table">${headHtml}<tbody></tbody></table>`,
      bodyChunks,
      html: `<table class="zl-crud-table">${headHtml}<tbody>${body}</tbody></table>`,
    };
  }

  function renderDatasetFocusedTable(groups, stores, api) {
    const allCols = [];
    for (const g of groups) for (const r of g.rows) allCols.push([g, r]);
    const totalCols = allCols.length;
    const cols = api.pageOf(totalCols, crudState.colPage, MAX_COLS);
    crudState.colPage = cols.page;
    const pageCols = allCols.slice(cols.start, cols.end);
    const shownGroups = regroup(pageCols);
    const shownCols = pageCols.map(([group, row]) => ({ group, row }));
    const used = new Set();
    for (const { row } of shownCols) for (const s of row.cells.keys()) used.add(s);
    const visibleStores = stores.filter((s) => used.has(s));
    const pg = api.pageOf(visibleStores.length, crudState.rowPage, ROWS_PER_PAGE);
    crudState.rowPage = pg.page;
    const pageStores = visibleStores.slice(pg.start, pg.end);
    const groupHead = shownGroups.map((g) => {
      const kindTag = g.kind === 'proc' ? 'PROC' : (g.kind === 'job' ? 'job' : '');
      return `<th class="zl-crud-group-col" colspan="${g.rows.length}" scope="colgroup"><button type="button" class="zl-crud-btn" data-member="${g.member}" title="${SC.hk(g.ref.slice(2))}: click for the impact of a change">${h(g.name)}${kindTag ? `<span class="zl-crud-kind-tag">${kindTag}</span>` : ''}</button>${codeBtnHtml(g.ref, g.name, `CRUD · ${g.name}`)}</th>`;
    }).join('');
    const stepHead = shownCols.map(({ row }, i) => `<th class="zl-crud-col zl-crud-step-col" scope="col" data-col="r${i}"><span class="zl-crud-step-tag">${h(stepLabel(row) || '—')}</span>${procTagHtml(row)}${progHtml(row)}${row.dd ? `<span class="zl-crud-step-tag">DD ${h(row.dd)}</span>` : ''}${grip(`c:r${i}`)}</th>`).join('');
    const rowBlocks = pageStores.map((s) => {
      const st = crud.stores[s];
      const t = storeTypeLabel(st);
      const tip = `${st.name} (${t || st.kind}): click for the impact of a change`;
      const cells = shownCols.map(({ group, row }) => renderCellTd(group, row, s, row.cells.get(s))).join('');
      return {
        html: `<tr><th class="zl-crud-ds-cell zl-crud-pin-ds" scope="row"><button type="button" class="zl-crud-btn" data-store="${s}" title="${SC.hk(tip)}">${breakDots(st.name)}</button></th><td class="zl-crud-type-cell zl-crud-pin-type">${typeBadgeHtml(st)}</td>${cells}</tr>`,
        rows: 1,
      };
    });
    const body = rowBlocks.map((b) => b.html).join('');
    const headHtml = `<thead><tr><th class="zl-crud-corner zl-crud-pin-ds" rowspan="2" scope="col">Dataset / Store${grip('ds')}</th><th class="zl-crud-corner zl-crud-pin-type" rowspan="2" scope="col">Type${grip('type')}</th>${groupHead}</tr><tr>${stepHead}</tr></thead>`;
    const bodyChunks = pageStores.length > CHUNK_THRESHOLD ? packHtmlChunks(rowBlocks, CHUNK_THRESHOLD, CHUNK_BATCH) : [];
    return {
      empty: !visibleStores.length,
      rowCount: pageStores.length,
      countText: `${stores.length} stores · ${groups.length} ${groups.length === 1 ? 'member' : 'members'} · ${totalCols} ${totalCols === 1 ? 'step' : 'steps'}${cols.pages > 1 ? ` (steps ${cols.start + 1}–${cols.end} in this view)` : ''}`,
      colPager: api.pagerHtml('zl-crud-cols', cols, totalCols, 'steps (columns)'),
      rowPager: api.pagerHtml('zl-crud-rows', pg, visibleStores.length, 'stores (rows)'),
      shellHtml: `<table class="zl-crud-table">${headHtml}<tbody></tbody></table>`,
      bodyChunks,
      html: `<table class="zl-crud-table">${headHtml}<tbody>${body}</tbody></table>`,
    };
  }

  function renderCrud(main, api) {
    const kinds = { all: crud.stores.length, dataset: 0, table: 0, ims_segment: 0 };
    for (const s of crud.stores) kinds[s.kind] = (kinds[s.kind] || 0) + 1;
    const segBtn = (group, key, label, title = '') => {
      const active = crudState[group] === key;
      let tone = '';
      if (active) {
        if (group === 'risk' && key === 'warn') tone = ' is-warn';
        else if (group === 'risk' && key === 'red') tone = ' is-danger';
        else if (((group === 'kind' || group === 'rows') && key !== 'all') || (group === 'procs' && key === 'show')) tone = ' is-filtered';
      }
      const tip = title ? ` title="${SC.hk(title)}"` : '';
      return `<button type="button" class="zl-crud-seg-btn${active ? ' active' : ''}${tone}" data-${group}="${key}" aria-pressed="${active ? 'true' : 'false'}"${tip}>${label}</button>`;
    };
    const fgroup = (label, ariaLabel, body) => `<div class="zl-crud-fgroup"><span class="zl-crud-flabel">${label}</span><div class="zl-crud-seg" role="group" aria-label="${SC.hk(ariaLabel)}">${body}</div></div>`;
    const rulesOpen = !!crudState.rulesOpen;
    main.innerHTML = `
      <div class="zl-page zl-crud-page">
        <header class="zl-page-hdr">
          <div>
            <h1>CRUD Matrix</h1>
            <p>Which job step, program or utility creates, reads, updates or deletes which dataset, table or IMS segment, alongside JCL DISP and hazard checks</p>
          </div>
          <div class="zl-crud-hdr-actions">
            ${api.searchBoxHtml('zl-crud-search', 'Job, step, program, dataset...', crudState.query)}
            <button type="button" class="zl-back-btn" id="zl-crud-csv">Download CSV</button>
          </div>
        </header>
        <div class="zl-crud-toolbar">
          ${fgroup('Focus', 'Matrix orientation',
            segBtn('axis', 'job', 'Job', 'Job-focused: jobs and steps as rows, stores as columns')
            + segBtn('axis', 'dataset', 'Dataset', 'Dataset-focused: stores as rows, job steps as columns'))}
          ${fgroup('Store', 'Store type',
            segBtn('kind', 'all', `All (${kinds.all})`, 'All store types')
            + segBtn('kind', 'dataset', `Datasets (${kinds.dataset})`, 'Datasets and VSAM files')
            + segBtn('kind', 'table', `DB2 (${kinds.table})`, 'DB2 tables')
            + segBtn('kind', 'ims_segment', `IMS (${kinds.ims_segment})`, 'IMS segments'))}
          ${fgroup('Scope', 'Row scope',
            segBtn('rows', 'all', 'All', 'Jobs and programs')
            + segBtn('rows', 'job', 'Jobs &amp; PROCs', 'Jobs and PROCs only')
            + segBtn('rows', 'program', 'Programs', 'Standalone programs only'))}
          ${fgroup('Risk', 'Hazard risk',
            segBtn('risk', 'all', 'All', 'All cells')
            + segBtn('risk', 'warn', 'Warnings', 'Warnings and dangers (yellow & red)')
            + segBtn('risk', 'red', 'Dangers', 'Dangers only (red)'))}
          ${fgroup('PROCs', 'PROC display',
            segBtn('procs', 'hide', 'In jobs', 'Show PROCs inside the jobs that call them')
            + segBtn('procs', 'show', 'Separate rows', 'Show PROCs on rows of their own too'))}
        </div>
        <div class="zl-crud-legend">
          ${Object.entries(LETTERS).map(([k, v]) => `<span class="zl-crud-legend-key">${letterChips(k)} ${h(v)}</span>`).join('')}
          <span class="zl-crud-legend-key" title="Jobs: the DISP their DDs code (hover for the steps)"><span class="zl-disp">DISP</span> JCL disposition</span>
          <button type="button" class="zl-crud-rules-btn" id="zl-crud-rules-btn" aria-expanded="${rulesOpen ? 'true' : 'false'}" aria-controls="zl-crud-rules-panel">
            <span class="zl-crud-risk-dot zl-crud-risk-dot-red" aria-hidden="true"></span>
            <span class="zl-crud-risk-dot zl-crud-risk-dot-yellow" aria-hidden="true"></span>
            <span>Hazard rules ?</span>
          </button>
          <span id="zl-crud-count" class="zl-crud-count" aria-live="polite"></span>
        </div>
        <div class="zl-crud-rules-panel" id="zl-crud-rules-panel"${rulesOpen ? '' : ' hidden'}>
          <div><span class="zl-disp">DISP</span> Jobs: the DISP their DDs code (hover for the steps)</div>
          <div><span class="zl-crud-risk-dot zl-crud-risk-dot-red"></span><strong>Red:</strong> C/U/D with SHR (not VSAM or a library member), R on NEW, MOD on PDS member</div>
          <div><span class="zl-crud-risk-dot zl-crud-risk-dot-yellow"></span><strong>Yellow:</strong> C/U/D with SHR on VSAM (SHAREOPTIONS) or a library member, R-only with OLD/MOD, MOD on VSAM, NEW,CATLG w/o abend DELETE</div>
        </div>
        <div id="zl-crud-colpager"></div>
        <div class="zl-crud-wrap" id="zl-crud-wrap"></div>
        <div id="zl-crud-rowpager"></div>
        <div class="zl-empty" id="zl-crud-empty" aria-live="polite" hidden>Nothing matches the filter.</div>
      </div>`;
    const wrap = main.querySelector('#zl-crud-wrap');
    const setImpactTarget = (target) => {
      const state = C.impactState || (C.impactState = { target: '' });
      state.target = target;
      api.setView('impact');
    };
    let activeChunkRender = null;
    const cancelChunkRender = () => {
      if (activeChunkRender) {
        activeChunkRender.cancel?.();
        activeChunkRender = null;
      }
    };
    const bindHeaderGrips = (root) => {
      if (!root?.querySelectorAll) return;
      root.querySelectorAll('[data-grip]').forEach((el) => {
        const resizeEv = typeof PointerEvent !== 'undefined' || 'onpointerdown' in el ? 'pointerdown' : 'mousedown';
        el.addEventListener(resizeEv, (ev) => startResize(ev, el.dataset.grip, el.parentElement, el));
        el.addEventListener('click', (ev) => ev.stopPropagation());
      });
    };
    const bindCrudInteractions = (root) => {
      if (!root?.querySelectorAll) return;
      root.querySelectorAll('[data-member]').forEach((el) => el.addEventListener('click', () => setImpactTarget(crud.members[+el.dataset.member].ref)));
      root.querySelectorAll('[data-store]').forEach((el) => el.addEventListener('click', () => setImpactTarget(+el.dataset.store)));
      root.querySelectorAll('[data-prog]').forEach((el) => el.addEventListener('click', () => setImpactTarget(el.dataset.prog)));
      if (hasCodeViewer()) {
        root.querySelectorAll('[data-crud-code]').forEach((el) => el.addEventListener('click', (ev) => {
          ev.preventDefault();
          ev.stopPropagation();
          const openCode = api?.openCode || window.ZL_OPEN_CODE;
          if (!openCode) return;
          const rawLines = String(el.dataset.crudLines || '').split(',').map((n) => parseInt(n, 10)).filter((n) => Number.isFinite(n) && n > 0);
          const opts = { context: el.dataset.crudCtx || '', label: el.dataset.crudLabel || '', triggerEl: el };
          if (rawLines.length > 1) { opts.lines = rawLines; opts.line = rawLines[0]; }
          else if (rawLines.length === 1) opts.line = rawLines[0];
          if (el.dataset.crudQuery) opts.query = el.dataset.crudQuery;
          openCode(el.dataset.crudCode, opts);
        }));
      }
    };
    const streamCrudChunksFallback = (tbody, chunks, onBatch, onDone) => {
      tbody.innerHTML = '';
      let idx = 0;
      const appendOne = () => {
        const html = chunks[idx++];
        if (typeof tbody.insertAdjacentHTML === 'function') tbody.insertAdjacentHTML('beforeend', html);
        else tbody.innerHTML += html;
        onBatch();
      };
      appendOne();
      if (idx >= chunks.length) {
        onDone?.();
        return { cancel() {} };
      }
      let cancelled = false;
      let rafId = null;
      const step = () => {
        rafId = null;
        if (cancelled || tbody.isConnected === false) return;
        appendOne();
        if (idx < chunks.length) rafId = requestAnimationFrame(step);
        else onDone?.();
      };
      rafId = requestAnimationFrame(step);
      return {
        cancel() {
          cancelled = true;
          if (rafId !== null && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(rafId);
        },
      };
    };
    function draw() {
      cancelChunkRender();
      const { groups, stores, redCount, yellowCount } = filteredModel();
      const rendered = crudState.axis === 'dataset'
        ? renderDatasetFocusedTable(groups, stores, api)
        : renderJobFocusedTable(groups, stores, api);
      main.querySelector('#zl-crud-empty').hidden = !rendered.empty;
      wrap.hidden = rendered.empty;
      const colPager = main.querySelector('#zl-crud-colpager');
      const rowPager = main.querySelector('#zl-crud-rowpager');
      colPager.innerHTML = rendered.empty ? '' : rendered.colPager;
      rowPager.innerHTML = rendered.empty ? '' : rendered.rowPager;
      api.bindPager(colPager, 'zl-crud-cols', (n) => { crudState.colPage = n; crudState.rowPage = 1; draw(); });
      api.bindPager(rowPager, 'zl-crud-rows', (n) => { crudState.rowPage = n; draw(); wrap.scrollTop = 0; });
      const riskSummary = (redCount || yellowCount) ? ` · ${redCount} red · ${yellowCount} yellow` : '';
      main.querySelector('#zl-crud-count').textContent = rendered.countText + riskSummary;
      const canChunk = rendered.bodyChunks.length > 1
        && typeof wrap.querySelector === 'function'
        && typeof requestAnimationFrame === 'function';
      if (canChunk) {
        wrap.innerHTML = rendered.shellHtml;
        applyWidths();
        const thead = wrap.querySelector('thead');
        const tbody = wrap.querySelector('tbody');
        if (tbody && typeof tbody.insertAdjacentHTML === 'function') {
          if (thead) {
            bindHeaderGrips(thead);
            bindCrudInteractions(thead);
          }
          let boundRows = 0;
          const bindNewRows = () => {
            const trs = tbody.querySelectorAll ? [...tbody.querySelectorAll('tr')] : [];
            for (let i = boundRows; i < trs.length; i++) bindCrudInteractions(trs[i]);
            boundRows = trs.length;
          };
          const renderChunked = window.ZL_SHELL?.renderChunkedRows;
          if (typeof renderChunked === 'function') {
            activeChunkRender = renderChunked(
              tbody,
              rendered.bodyChunks,
              (chunkHtml) => chunkHtml,
              {
                chunkSize: 1,
                clear: true,
                onChunk: bindNewRows,
                onDone: () => { activeChunkRender = null; },
              },
            );
          } else {
            activeChunkRender = streamCrudChunksFallback(
              tbody,
              rendered.bodyChunks,
              bindNewRows,
              () => { activeChunkRender = null; },
            );
          }
          return;
        }
      }
      wrap.innerHTML = rendered.html;
      applyWidths();
      bindHeaderGrips(wrap);
      bindCrudInteractions(wrap);
    }
    const firstPage = () => { crudState.rowPage = 1; crudState.colPage = 1; };
    // a search still waiting for the pause in typing is taken before a pill
    // or Download CSV acts, so neither works on the text before it
    const takeTyped = () => {
      const typed = main.querySelector('#zl-crud-search')?.value;
      if (typeof typed !== 'string' || typed === crudState.query) return false;
      crudState.query = typed;
      firstPage();
      return true;
    };
    const segTone = (group, key, active) => {
      if (!active) return '';
      if (group === 'risk' && key === 'warn') return 'is-warn';
      if (group === 'risk' && key === 'red') return 'is-danger';
      if (((group === 'kind' || group === 'rows') && key !== 'all') || (group === 'procs' && key === 'show')) return 'is-filtered';
      return '';
    };
    api.bindSearchBox('zl-crud-search', (val) => { crudState.query = val; firstPage(); draw(); }, 200);
    const bindSeg = (group) => {
      const btns = [...main.querySelectorAll(`[data-${group}]`)];
      btns.forEach((b) => b.addEventListener('click', () => {
        const val = b.dataset[group];
        const typedChanged = takeTyped();
        if (crudState[group] === val && !typedChanged) return;
        crudState[group] = val;
        firstPage();
        btns.forEach((btn) => {
          const k = btn.dataset[group];
          const active = k === val;
          const tone = segTone(group, k, active);
          btn.classList?.toggle?.('active', active);
          btn.classList?.toggle?.('is-filtered', tone === 'is-filtered');
          btn.classList?.toggle?.('is-warn', tone === 'is-warn');
          btn.classList?.toggle?.('is-danger', tone === 'is-danger');
          btn.setAttribute?.('aria-pressed', active ? 'true' : 'false');
        });
        draw();
      }));
    };
    ['axis', 'kind', 'rows', 'risk', 'procs'].forEach(bindSeg);
    const rulesBtn = main.querySelector('#zl-crud-rules-btn');
    const rulesPanel = main.querySelector('#zl-crud-rules-panel');
    rulesBtn?.addEventListener('click', () => {
      crudState.rulesOpen = !crudState.rulesOpen;
      rulesPanel.hidden = !crudState.rulesOpen;
      rulesBtn.setAttribute?.('aria-expanded', String(crudState.rulesOpen));
    });
    main.querySelector('#zl-crud-csv').addEventListener('click', () => {
      if (takeTyped()) draw();
      csv();
    });
    draw();
  }

  Object.assign(C, {
    crudState,
    PINS,
    widthCss,
    applyWidths,
    startResize,
    stepRuns,
    regroup,
    renderJobFocusedTable,
    renderDatasetFocusedTable,
    renderCrud,
  });
})();
