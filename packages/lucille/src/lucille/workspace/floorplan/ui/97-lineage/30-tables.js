// lucille: Data Lineage badge/evidence formatters and browse/edge tables.
(() => {
  'use strict';

  const L = window.ZL_LINEAGE;
  if (!L) return;
  const { SC, h, hk, stores, edges, VIA_LABELS, kindMeta } = L;

  const trunc = (text, maxLen) => {
    const fn = window.ZL_UTIL?.trunc;
    if (fn) return fn(text, maxLen);
    const s = String(text ?? '');
    return s.length > maxLen ? s.slice(0, maxLen - 1) + '…' : s;
  };
  const breakAtDots = (text) => {
    const fn = window.ZL_UTIL?.breakAtDots;
    if (fn) return fn(text);
    return h(text).replace(/\./g, '.<wbr>');
  };

  function kindBadge(kind) {
    const m = kindMeta(kind);
    return `<span class="zl-lin-tag" style="background:${m.bg};color:${m.color}">${h(m.label)}</span>`;
  }

  function evidenceText(e) {
    const d = e.d || {};
    const parts = [];
    if (d.source_dd || d.target_dd) parts.push(`DD ${d.source_dd || '?'} → ${d.target_dd || '?'}`);
    if (d.source_fd || d.target_fd) parts.push(`FD ${d.source_fd || '?'} → ${d.target_fd || '?'}`);
    if (d.via_temp) parts.push(`via ${d.via_temp}${d.origin_step ? ` (from ${d.origin_step})` : ''}`);
    if (d.written_by) parts.push(d.written_by);
    if (d.source_cics_file) parts.push(`CICS ${d.source_cics_file}`);
    if (d.target_cics_file) parts.push(`CICS ${d.target_cics_file}`);
    if (d.transactions?.length) parts.push(`TRAN ${d.transactions.join(', ')}`);
    if (d.field_evidence) parts.push('field flow');
    return parts.join(' · ');
  }

  function pairLabel(list) {
    const first = list[0];
    const base = [first.p, first.j].filter(Boolean).join(' · ') || VIA_LABELS[first.v] || first.v;
    return list.length > 1 ? `${base} +${list.length - 1}` : base;
  }

  function hasCodeViewer() {
    if (window.FLOORPLAN_FEATURES && typeof window.FLOORPLAN_FEATURES.codeViewer === 'boolean') {
      return window.FLOORPLAN_FEATURES.codeViewer;
    }
    return typeof window.ZL_OPEN_CODE === 'function';
  }

  const CODE_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>';
  function linCodeBtn(ref, label, opts = {}) {
    if (!hasCodeViewer()) return '';
    if (!ref || !String(ref).startsWith('f:')) return '';
    const p = String(ref).slice(2);
    const qAttr = opts.query ? ` data-lin-query="${hk(opts.query)}"` : '';
    const ctxAttr = opts.context ? ` data-lin-ctx="${hk(opts.context)}"` : '';
    return `<button type="button" class="zl-lin-code-btn" data-lin-code="${hk(p)}" data-lin-label="${hk(label || p)}"${qAttr}${ctxAttr} title="View source of ${hk(label || p)}" aria-label="View source of ${hk(label || p)}">${CODE_ICON}</button>`;
  }

  function renderEdgeTable(title, items, emptyText, api, pagerId, page) {
    if (!items.length) {
      return `<section class="zl-lin-sec"><h3>${h(title)} <span class="zl-cell-muted" style="font-weight:400">(0)</span></h3><div class="zl-lin-note">${h(emptyText)}</div></section>`;
    }
    const rowsPerPage = L.ROWS_PER_PAGE || 50;
    const sorted = items.slice().sort((a, b) =>
      a.hop - b.hop
      || stores[a.edge.s].name.localeCompare(stores[b.edge.s].name)
      || stores[a.edge.t].name.localeCompare(stores[b.edge.t].name)
    );
    const pg = api.pageOf(sorted.length, page, rowsPerPage);
    const rows = sorted.slice(pg.start, pg.end).map(({ edge: e, hop }) => {
      const src = stores[e.s];
      const dst = stores[e.t];
      const progCode = e.pf ? linCodeBtn(e.pf, e.p, { context: `Lineage · ${src.name} → ${dst.name}` }) : '';
      const progMain = e.p
        ? (e.pf && SC.exists(e.pf)
          ? `<button type="button" class="zl-lin-link" data-open-ref="${hk(e.pf)}" title="Open ${hk(e.p)} on map">${h(e.p)}</button>`
          : `<span class="zl-mono">${h(e.p)}</span>`)
        : '<span class="zl-cell-muted">—</span>';
      const progCell = progCode ? `<span class="zl-lin-ref-wrap">${progMain}${progCode}</span>` : progMain;
      const jobText = e.j ? `${e.j}${e.st ? '.' + e.st : ''}` : '';
      const jobCode = e.jf ? linCodeBtn(e.jf, jobText, { query: e.st || '', context: `Lineage · ${jobText}` }) : '';
      const jobMain = jobText
        ? (e.jf && SC.exists(e.jf)
          ? `<button type="button" class="zl-lin-link" data-open-ref="${hk(e.jf)}" title="Open job ${hk(e.j)} on map">${h(jobText)}</button>`
          : `<span class="zl-mono">${h(jobText)}</span>`)
        : '<span class="zl-cell-muted">—</span>';
      const jobCell = jobCode ? `<span class="zl-lin-ref-wrap">${jobMain}${jobCode}</span>` : jobMain;
      const ev = evidenceText(e);
      return `<tr>
        <td><span class="zl-lin-hop">${hop}</span></td>
        <td><div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">${kindBadge(src.kind)}<button type="button" class="zl-lin-link" data-center-idx="${e.s}" title="Center lineage on ${hk(src.name)}">${h(src.name)}</button></div></td>
        <td><div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">${kindBadge(dst.kind)}<button type="button" class="zl-lin-link" data-center-idx="${e.t}" title="Center lineage on ${hk(dst.name)}">${h(dst.name)}</button></div></td>
        <td>${progCell}</td>
        <td>${jobCell}</td>
        <td><div>${h(VIA_LABELS[e.v] || e.v)}</div>${ev ? `<div class="zl-lin-ev">${h(ev)}</div>` : ''}</td>
      </tr>`;
    }).join('');
    return `<section class="zl-lin-sec">
      <h3>${h(title)} <span class="zl-cell-muted" style="font-weight:400">(${items.length})</span></h3>
      <div class="zl-lin-tbl-wrap">
        <table class="zl-lin-tbl">
          <thead><tr><th>Hop</th><th>Source</th><th>Target</th><th>Program</th><th>Job / Step</th><th>How / Evidence</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
      ${api.pagerHtml(pagerId, pg, sorted.length, 'relations')}
    </section>`;
  }

  function renderBrowse(body, api, redraw) {
    if (!stores.length) {
      body.innerHTML = `<div class="zl-empty">No datasets, VSAM files, DB2 tables or IMS segments were found in this scan.</div>`;
      return;
    }
    const state = L.state;
    const rowsPerPage = L.ROWS_PER_PAGE || 50;
    const q = state.query.trim().toLowerCase();
    const list = stores
      .map((s, idx) => ({ s, idx }))
      .filter(({ s }) => (state.kindFilter === 'all' || kindMeta(s.kind).group === state.kindFilter)
        && (!q || s.name.toLowerCase().includes(q) || (s.dbd && s.dbd.toLowerCase().includes(q))))
      .sort((a, b) => (((b.s.in || 0) + (b.s.out || 0)) - ((a.s.in || 0) + (a.s.out || 0))) || a.s.name.localeCompare(b.s.name));

    if (!list.length) {
      body.innerHTML = `<div class="zl-empty">No stores match your filter.</div>`;
      return;
    }
    const browseKey = `${q}|${state.kindFilter}`;
    if (state.browseKey !== browseKey) {
      state.browseKey = browseKey;
      state.browsePage = 1;
    }
    const pg = api.pageOf(list.length, state.browsePage, rowsPerPage);
    state.browsePage = pg.page;
    const shown = list.slice(pg.start, pg.end);
    body.innerHTML = `
      <div class="zl-lin-note">Select any store below to trace its upstream predecessors, downstream successors, and mediating programs &amp; jobs. ${list.length.toLocaleString()} stores (${edges.length.toLocaleString()} dataflow relations total).</div>
      <div class="zl-lin-tbl-wrap">
        <table class="zl-lin-tbl">
          <thead><tr><th>Store</th><th>Type</th><th>Predecessors</th><th>Successors</th><th>Details</th></tr></thead>
          <tbody>
            ${shown.map(({ s, idx }) => `
              <tr style="cursor:pointer" data-pick-store="${idx}">
                <td><button type="button" class="zl-lin-link" data-pick-store="${idx}">${h(s.name)}</button></td>
                <td>${kindBadge(s.kind)}</td>
                <td class="zl-mono">${s.in || 0}</td>
                <td class="zl-mono">${s.out || 0}</td>
                <td class="zl-mono zl-cell-muted">${h([s.dbd ? 'DBD ' + s.dbd : '', s.cics_files?.length ? 'CICS ' + s.cics_files.join(', ') : ''].filter(Boolean).join(' · ') || '—')}</td>
              </tr>`).join('')}
          </tbody>
        </table>
      </div>
      ${api.pagerHtml('zl-lin-browse-pager', pg, list.length, 'stores')}`;
    api.bindPager(body, 'zl-lin-browse-pager', (n) => {
      state.browsePage = n;
      renderBrowse(body, api, redraw);
      body.scrollIntoView({ block: 'start' });
    });
    body.querySelectorAll('[data-pick-store]').forEach((el) => {
      el.addEventListener('click', (ev) => {
        ev.stopPropagation();
        L.selectStore(+el.dataset.pickStore);
        redraw();
      });
    });
  }

  Object.assign(L, {
    trunc,
    breakAtDots,
    kindBadge,
    evidenceText,
    pairLabel,
    linCodeBtn,
    renderEdgeTable,
    renderBrowse,
  });
})();
