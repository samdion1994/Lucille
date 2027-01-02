// lucille: Stitch shell Screens view (BMS maps and online screens).
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;
  const {
    SC,
    h,
    hk,
    PAGE_SIZE,
    projectName,
    ICONS,
    screens,
    flowById,
    searchBoxHtml,
    bindSearchBox,
    updateSortHeaders,
    bindRowActivation,
    editorHref,
    hasCodeViewer,
    openCode,
  } = S;

  // ---------- View: Screens ----------
  const screensState = { activeTag: 'ALL', query: '', page: 1, sortKey: null, sortDir: 'asc' };

  function buildScreenItems() {
    // An MQ message program has a transaction but no screen (no BMS or MFS map)
    const shown = screens.filter((s) => {
      const t = s.tags || [];
      return !t.includes('MQ') || t.includes('BMS') || t.includes('MFS');
    });
    const cleanScreenDesc = (raw) => String(raw || '').replace(/^(?:CICS|IMS)\s+transaction\s+\S+\s+starts\s+program\s+\S+[:.\s—-]+/i, '').trim();
    return shown.map((s) => {
      const prog = (s.file || '').split('/').pop().replace(/\.[^.]+$/, '');
      const tags = Array.isArray(s.tags) && s.tags.length ? s.tags : (s.fw ? [s.fw] : []);
      const bmsCount = (s.behind || []).filter((b) => b.kind === 'part').length;
      const hasBehind = (s.behind || []).some((b) => SC.exists(b.id));
      const fallbackDesc = `${bmsCount ? bmsCount + ' BMS map' + (bmsCount > 1 ? 's' : '') : 'Screen program'}`;
      const rawDesc = s.description || fallbackDesc;
      const shortDesc = cleanScreenDesc(s.description) || rawDesc;
      return {
        id: s.id || s.file,
        name: s.name || s.url || prog,
        entry: s.url || '—',
        prog,
        file: s.file || '',
        desc: shortDesc,
        fullDesc: rawDesc,
        tags,
        journey: s.journey && flowById.has(s.journey) ? s.journey : '',
        hasBehind,
        raw: s,
      };
    });
  }

  function renderScreens() {
    const main = S.main;
    if (!main) return;

    const items = buildScreenItems();

    const tagCounts = new Map([['ALL', items.length]]);
    for (const it of items) {
      for (const t of it.tags) tagCounts.set(t, (tagCounts.get(t) || 0) + 1);
    }
    const tags = ['ALL', ...[...tagCounts.keys()].filter((k) => k !== 'ALL')];
    if (!tags.includes(screensState.activeTag)) screensState.activeTag = 'ALL';

    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Screens</h1>
            <p>BMS maps and online screens across ${h(projectName)}</p>
          </div>
          ${searchBoxHtml('zl-scr-search', 'Search screen, mapset, or program...', screensState.query)}
        </header>
        <div class="zl-filter-bar" id="zl-scr-pills">
          ${tags.map((t) => `<button type="button" class="zl-filter-pill ${t === screensState.activeTag ? 'active' : ''}" aria-pressed="${t === screensState.activeTag ? 'true' : 'false'}" data-tag="${hk(t)}">${h(t === 'ALL' ? 'All' : t)} (${tagCounts.get(t)})</button>`).join('')}
        </div>
        <div class="zl-table-scroll">
          <div class="zl-table-hdr">
            <button type="button" class="zl-sort-btn zl-col-3" data-sort="name" aria-sort="none"><span>Screen</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-2" data-sort="entry" aria-sort="none"><span>Entry / Mapset</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-2" data-sort="prog" aria-sort="none"><span>Program</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-3" data-sort="desc" aria-sort="none"><span>Details</span>${ICONS.sort}</button>
            <div class="zl-col-2 zl-right">Action</div>
          </div>
          <div class="zl-table-body" id="zl-scr-body"></div>
        </div>
        <div class="zl-empty" id="zl-scr-empty" hidden>${items.length ? 'No screens match your current filter.' : 'No BMS maps or online screens were found in this scan.'}</div>
        <div class="zl-pager">
          <span id="zl-scr-count"></span>
          <div class="zl-pager-btns" id="zl-scr-pager-btns">
            <button type="button" id="zl-scr-prev">← Prev</button>
            <span id="zl-scr-page"></span>
            <button type="button" id="zl-scr-next">Next →</button>
          </div>
        </div>
      </div>
    `;

    const body = document.getElementById('zl-scr-body');
    const empty = document.getElementById('zl-scr-empty');
    const countEl = document.getElementById('zl-scr-count');
    const pageEl = document.getElementById('zl-scr-page');
    const pagerBtns = document.getElementById('zl-scr-pager-btns');
    const prevBtn = document.getElementById('zl-scr-prev');
    const nextBtn = document.getElementById('zl-scr-next');
    let currentSlice = [];
    const activateScreenRow = (el) => {
      const it = currentSlice[+el.dataset.sidx];
      if (!it) return;
      if (it.raw?.bms_maps?.length) S.renderScreenDetail?.(it, items, renderScreens);
      else if (it.journey) S.playInMap(it.journey);
      else if (it.hasBehind) S.showScreenBehind(it.raw);
      else S.openInMap('f:' + it.file);
    };

    function draw() {
      const q = screensState.query.trim().toLowerCase();
      let list = items.filter((r) => (screensState.activeTag === 'ALL' || r.tags.includes(screensState.activeTag))
        && (!q || r.name.toLowerCase().includes(q) || r.entry.toLowerCase().includes(q) || r.prog.toLowerCase().includes(q) || r.desc.toLowerCase().includes(q) || r.fullDesc.toLowerCase().includes(q)));
      if (screensState.sortKey) {
        const k = screensState.sortKey;
        list = list.slice().sort((a, b) => {
          const cmp = String(a[k]).localeCompare(String(b[k]));
          return screensState.sortDir === 'asc' ? cmp : -cmp;
        });
      }
      updateSortHeaders(main, screensState.sortKey, screensState.sortDir);
      const total = list.length;
      const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
      if (screensState.page > pages) screensState.page = pages;
      const start = (screensState.page - 1) * PAGE_SIZE;
      const slice = list.slice(start, start + PAGE_SIZE);
      currentSlice = slice;

      empty.hidden = total > 0;
      const cvEnabled = hasCodeViewer();
      body.innerHTML = slice.map((r, i) => {
        const mapTip = r.journey ? 'Follow journey in map' : r.hasBehind ? 'Inspect flow in map' : 'Open in map';
        const hasScreen = (r.raw?.bms_maps || []).length > 0;
        const scrBtn = hasScreen
          ? `<button type="button" class="zl-icon-btn" data-scr-view="${i}" title="Preview 3270 screen" aria-label="Preview 3270 screen">${ICONS.screens}</button>`
          : '';
        let codeBtn = '';
        if (cvEnabled) {
          codeBtn = r.file
            ? `<button type="button" class="zl-icon-btn" data-scr-code="${i}" title="${hk('View source of ' + r.file)}" aria-label="${hk('View source of ' + (r.prog || r.name))}">${ICONS.code}</button>`
            : `<button type="button" class="zl-icon-btn" disabled title="Source path unavailable" aria-label="Source path unavailable">${ICONS.code}</button>`;
        } else {
          const vsUrl = editorHref(r.file);
          codeBtn = vsUrl
            ? `<a class="zl-icon-btn" href="${hk(vsUrl)}" data-scr-vs="${i}" title="${hk('Open ' + r.file + ' in VS Code')}" aria-label="${hk('Open ' + r.file + ' in VS Code')}">${ICONS.code}</a>`
            : `<button type="button" class="zl-icon-btn" disabled title="Source path unavailable" aria-label="Source path unavailable">${ICONS.code}</button>`;
        }
        return `
        <div class="zl-row" tabindex="0" role="button" data-sidx="${i}" title="${hk(r.name)} (${hk(r.prog || r.file)}) — Click to ${hasScreen ? 'preview screen' : r.journey ? 'follow journey' : r.hasBehind ? 'inspect flow' : 'open in map'}">
          <div class="zl-col-3">
            <div class="zl-cell-title zl-trunc" title="${hk(r.name)}">${h(r.name)}</div>
            ${r.tags.length ? `<div style="display:flex;gap:4px;flex-wrap:wrap;margin-top:4px;">${r.tags.map((t) => `<span class="zl-badge ${t === 'BMS' ? 'blue' : t === 'IMS' ? 'green' : t === 'MQ' ? 'peach' : 'muted'}">${h(t)}</span>`).join('')}</div>` : ''}
          </div>
          <div class="zl-col-2"><span class="zl-badge zl-badge-trunc ${r.tags.includes('BMS') ? 'blue' : ''}" title="${hk(r.entry)}">${h(r.entry)}</span></div>
          <div class="zl-col-2 zl-mono zl-cell-muted zl-trunc" title="${hk(r.file)}">${h(r.prog)}</div>
          <div class="zl-col-3 zl-cell-muted zl-trunc" title="${hk(r.fullDesc)}">${h(r.desc)}</div>
          <div class="zl-col-2 zl-right">
            <div class="zl-icon-actions">
              <button type="button" class="zl-icon-btn" data-scr-map="${i}" title="${hk(mapTip)}" aria-label="${hk(mapTip)}">${ICONS.map}</button>
              ${scrBtn}
              ${codeBtn}
            </div>
          </div>
        </div>
      `;
      }).join('');
      bindRowActivation(body, '.zl-row', activateScreenRow);
      body.querySelectorAll('[data-scr-map]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const it = slice[+btn.dataset.scrMap];
          if (!it) return;
          if (it.journey) S.playInMap(it.journey);
          else if (it.hasBehind) S.showScreenBehind(it.raw);
          else S.openInMap('f:' + it.file);
        });
      });
      body.querySelectorAll('[data-scr-view]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const it = slice[+btn.dataset.scrView];
          if (!it) return;
          S.renderScreenDetail?.(it, items, renderScreens);
        });
      });
      body.querySelectorAll('[data-scr-vs]').forEach((lnk) => {
        lnk.addEventListener('click', (ev) => {
          ev.stopPropagation();
        });
      });
      body.querySelectorAll('[data-scr-code]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const it = slice[+btn.dataset.scrCode];
          if (it && it.file) openCode(it.file, { label: it.prog || it.name, context: `Screen · ${it.name}`, triggerEl: btn });
        });
      });
      countEl.textContent = total ? `Showing ${start + 1}–${Math.min(start + PAGE_SIZE, total)} of ${total} screens` : '0 screens';
      pageEl.textContent = `Page ${screensState.page} of ${pages}`;
      pagerBtns.hidden = pages <= 1;
      prevBtn.disabled = screensState.page <= 1;
      nextBtn.disabled = screensState.page >= pages;
    }

    bindSearchBox('zl-scr-search', (val) => { screensState.query = val; screensState.page = 1; draw(); });
    main.querySelectorAll('#zl-scr-pills .zl-filter-pill').forEach((b) => {
      b.addEventListener('click', () => {
        screensState.activeTag = b.dataset.tag;
        screensState.page = 1;
        main.querySelectorAll('#zl-scr-pills .zl-filter-pill').forEach((x) => {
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
        screensState.sortDir = screensState.sortKey === k && screensState.sortDir === 'asc' ? 'desc' : 'asc';
        screensState.sortKey = k;
        screensState.page = 1;
        draw();
      });
    });
    prevBtn.addEventListener('click', () => { if (screensState.page > 1) { screensState.page--; draw(); } });
    nextBtn.addEventListener('click', () => { if (!nextBtn.disabled) { screensState.page++; draw(); } });
    S.bindListKeyNav?.(main, {
      rowSelector: '.zl-row',
      onActivate: activateScreenRow,
      onPrevPage: () => { if (screensState.page > 1) { screensState.page--; draw(); } },
      onNextPage: () => { if (!nextBtn.disabled) { screensState.page++; draw(); } },
    });
    draw();
  }

  S.getScreenItems = buildScreenItems;
  S.registerView('screens', renderScreens);
})();
