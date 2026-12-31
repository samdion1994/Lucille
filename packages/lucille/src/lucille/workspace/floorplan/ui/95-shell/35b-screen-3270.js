// lucille: Stitch shell 3270 BMS/MFS screen preview renderer and detail view.
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;
  const {
    SC,
    h,
    hk,
    ICONS,
    bindRowActivation,
    hasCodeViewer,
    openCode,
  } = S;

  const BMS_COLORS = Object.freeze({
    BLUE: '#60a5fa',
    RED: '#f87171',
    PINK: '#f472b6',
    GREEN: '#4ade80',
    TURQUOISE: '#2dd4bf',
    YELLOW: '#facc15',
    NEUTRAL: '#e2e8f0',
  });

  // An IMS MFS input field shows its DFLD name, as an output field does,
  // so the preview tells which field is which (issue 185); a BMS input
  // field stays blank, as the terminal shows it.
  function fieldName(f) {
    const name = f.n || 'OUT';
    const len = Math.max(1, f.l || name.length);
    return name.length <= len ? name : name.slice(0, len);
  }

  function fieldText(f) {
    if (f.i !== undefined && f.i !== null) return String(f.i);
    // a named input field shows its name, BMS and MFS alike (issue 185)
    if (f.k === 'input' && f.n) return fieldName(f);
    if (f.k === 'input') {
      const isDrk = (f.a || []).includes('DRK');
      const len = Math.max(1, f.l || 1);
      return isDrk ? '*'.repeat(Math.min(len, 8)) : '';
    }
    if (f.k === 'output') return fieldName(f);
    return '';
  }

  // OCCURS=n repeats a field n times, each one attribute byte after the
  // last; a field past the right edge wraps onto the next row, as on a 3270.
  // A field never covers more than the screen: LENGTH, OCCURS and the
  // pieces drawn are all bounded by its cells, so a bad map cannot hang
  // the page.
  function pieces(f, txt, len, r0, c0, rows = 24, cols = 80) {
    const out = [];
    // the screen's cells, and never more than a fixed budget (a map
    // with SIZE=(1000000,80) is no reason to draw millions of spans)
    const cells = Math.min(rows * cols, 24 * 80 * 4);
    const size = Math.min(Math.max(1, Math.floor(Number(len) || 1)), cells);
    const occ = Math.min(Math.max(1, Math.floor(Number(f.occ) || 1)), cells);
    let pos = (r0 - 1) * cols + (c0 - 1);
    let drawn = 0;
    for (let o = 0; o < occ && drawn < cells; o++) {
      let left = size;
      let p = pos;
      let shown = txt;
      while (left > 0 && drawn < cells) {
        const r = Math.floor(p / cols) % rows;
        const c = p % cols;
        const n = Math.min(left, cols - c);
        out.push({ r: r + 1, c: c + 1, n, txt: shown.slice(0, n) });
        shown = shown.slice(n);
        left -= n;
        p += n;
        drawn += n;
      }
      pos += size + 1;
    }
    return out;
  }

  function renderScreenDetail(it, items, onBack) {
    const main = S.main;
    if (!main) return;

    const screenItems = Array.isArray(items) ? items : [];
    const backFn = typeof onBack === 'function' ? onBack : () => S.views.screens?.();
    const s = it.raw;
    const maps = s.bms_maps || [];
    let mapIdx = 0;

    function paint() {
      const m = maps[mapIdx] || maps[0];
      const ol = (m && m.ol) || 1;
      const oc = (m && m.oc) || 1;
      // The terminal, not the map: a map placed with LINE=/COLUMN= draws its
      // fields at row + LINE - 1, so the grid must reach them (24x80 at least).
      const rows = Math.max(24, ol - 1 + (m ? (m.rows || 24) : 24));
      const cols = Math.max(80, oc - 1 + (m ? (m.cols || 80) : 80));

      const cellsHtml = m ? (m.fields || []).flatMap((f, idx) => {
        const attrs = f.a || [];
        const isBrt = attrs.includes('BRT');
        const isDrk = attrs.includes('DRK');
        const isIc = attrs.includes('IC');
        const txt = fieldText(f);
        const len = Math.max(1, f.l || txt.length || 1);
        const r = Math.max(1, (f.r || 1) + ol - 1);
        const c = Math.max(1, (f.c || 1) + oc - 1);
        const clr = BMS_COLORS[(f.clr || '').toUpperCase()] || '';
        const kindCls = 'k-' + String(f.k || 'other').replace(/[^a-zA-Z0-9_-]/g, '');
        const cls = [
          'zl-bms-cell',
          kindCls,
          f.n ? 'is-named' : '',
          isBrt ? 'is-brt' : '',
          isDrk ? 'is-drk' : '',
          isIc ? 'has-ic' : '',
        ].filter(Boolean).join(' ');
        const tip = `${f.n ? f.n + ' · ' : ''}${f.k} · (${r},${c}) len=${len}${f.occ > 1 ? ' · OCCURS=' + f.occ : ''}${attrs.length ? ' · ' + attrs.join(',') : ''}${f.clr ? ' · ' + f.clr : ''}`;
        const namedAttrs = f.n ? ` tabindex="0" aria-label="${hk(tip)}"` : '';
        return pieces(f, txt, len, r, c, rows, cols).map((pc) => {
          const style = [
            `left:${pc.c - 1}ch`,
            `top:${((pc.r - 1) * 1.38).toFixed(2)}em`,
            `width:${pc.n}ch`,
            clr && f.k !== 'input' ? `color:${clr}` : '',
          ].filter(Boolean).join(';');
          return `<span class="${hk(cls)}" data-fidx="${idx}" style="${hk(style)}" title="${hk(tip)}"${namedAttrs}>${h(pc.txt)}</span>`;
        });
      }).join('') : '';

      const cvEnabled = hasCodeViewer();
      const behind = (s.behind || []).filter((b) => b.kind !== 'screen');
      const nextList = s.next || [];
      const mapKindLbl = m?.kind === 'mfs' ? 'MFS' : 'BMS';

      main.innerHTML = `
        <div class="zl-page">
          <div class="zl-detail-actions">
            <button type="button" class="zl-back-btn" id="zl-scr-back">← Back to Screens</button>
            <div class="zl-detail-actions-right">
              ${cvEnabled && m?.file ? `<button type="button" class="zl-back-btn zl-code-btn-primary" id="zl-scr-view-bms">${ICONS.code}<span>View ${mapKindLbl}</span></button>` : ''}
              ${cvEnabled && it.file ? `<button type="button" class="zl-back-btn" id="zl-scr-view-prog">${ICONS.code}<span>View Program</span></button>` : ''}
              ${it.journey ? `<button type="button" class="zl-back-btn" id="zl-scr-journey">Follow journey →</button>` : ''}
              ${it.hasBehind ? `<button type="button" class="zl-back-btn" id="zl-scr-behind">Inspect flow →</button>` : ''}
              <button type="button" class="zl-back-btn" id="zl-scr-map">Open in map →</button>
            </div>
          </div>
          <header class="zl-page-hdr">
            <div>
              <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
                <h1>${h(it.name)}</h1>
                <span class="zl-badge blue">${h(it.entry)}</span>
                <span class="zl-badge muted">${h(it.prog)}</span>
              </div>
              <p>${h(String(it.desc || '').replace(/\.\s*$/, ''))}${m ? ` · ${mapKindLbl} source: ${cvEnabled ? `<button type="button" class="zl-path-btn" id="zl-scr-bms-path" title="View source of ${hk(m.file)}">${h(m.file)}</button>` : `<span class="zl-mono">${h(m.file)}</span>`}` : ''}</p>
            </div>
          </header>

          ${maps.length > 1 ? `
            <div class="zl-filter-bar" id="zl-bms-map-pills" style="padding-bottom:6px;">
              ${maps.map((mp, i) => `<button type="button" class="zl-filter-pill ${i === mapIdx ? 'active' : ''}" aria-pressed="${i === mapIdx ? 'true' : 'false'}" data-midx="${i}">${h(mp.mapset)}.${h(mp.map)} (${h(mp.rows)}×${h(mp.cols)})</button>`).join('')}
            </div>
          ` : ''}

          ${m ? `
            <section class="zl-detail-sec" style="margin-top:18px;">
              <h2>3270 ${m.kind === 'mfs' ? 'IMS MFS' : 'BMS'} Screen Preview — ${h(m.mapset)}.${h(m.map)} (${rows}×${cols})</h2>
              <div class="zl-bms-bezel">
                <div class="zl-bms-topbar">
                  <span>3270 TERMINAL · ${h(m.mapset)} / ${h(m.map)}</span>
                  <span class="zl-bms-topbar-right">
                    <span>${(m.fields || []).length} fields (${(m.fields || []).filter((f) => f.k === 'input').length} input, ${(m.fields || []).filter((f) => f.k === 'output').length} output)</span>
                    <button type="button" class="zl-bms-fit-btn" id="zl-bms-fit-btn" aria-pressed="false" title="Scale 80-column screen to fit container width">Fit width</button>
                  </span>
                </div>
                <div class="zl-bms-viewport" id="zl-bms-viewport">
                  <div class="zl-bms-grid" id="zl-bms-grid" style="width:${cols}ch;height:${(rows * 1.38).toFixed(2)}em;">${cellsHtml}</div>
                </div>
                <div class="zl-bms-statusbar">
                  <span id="zl-bms-hover" aria-live="polite">${cvEnabled ? 'Hover or focus a named field to inspect it; click to find it in source.' : 'Hover or focus a named field to inspect its COBOL name, position, and attributes.'} <span class="zl-bms-scroll-hint">Swipe horizontally or tap Fit width.</span></span>
                  <div class="zl-bms-legend">
                    <span class="zl-bms-swatch"><i style="background:rgba(96,165,250,0.45);border-bottom:1px solid #60a5fa"></i>Input</span>
                    <span class="zl-bms-swatch"><i style="background:rgba(203,213,225,0.25);border-bottom:1px dashed #94a3b8"></i>Output</span>
                    <span class="zl-bms-swatch"><i style="background:#4ade80"></i>Constant</span>
                  </div>
                </div>
              </div>
              <p style="font-size:12px;color:var(--frappe-subtext0);margin-top:8px;">${m.kind === 'mfs' ? 'Static layout rendered from IMS MFS source (<code>FMT</code>/<code>DPAGE</code>/<code>DFLD</code>).' : 'Static layout rendered from BMS source (<code>DFHMSD</code>/<code>DFHMDI</code>/<code>DFHMDF</code>).'} Dynamic COBOL values and runtime attribute overrides require running the program.</p>
            </section>
          ` : ''}

          ${behind.length ? `
            <section class="zl-detail-sec">
              <h2>Behind this screen (${behind.length})</h2>
              <div class="zl-table-scroll zl-table-compact">
                <div class="zl-table-body">
                  ${behind.map((b) => {
                    const cleanId = String(b.id || '')
                      .replace(/^[fn]:/, '')
                      .replace(/^ext\.(?:datasets|db2|ims|cics|mq)\./, '')
                      .replace(/^ext\./, '');
                    const canOpen = !!(b.id && SC.exists(b.id));
                    const isFile = typeof b.id === 'string' && b.id.startsWith('f:');
                    const codeBtn = cvEnabled && isFile
                      ? `<button type="button" class="zl-inline-code-btn" data-scr-ref-code="${hk(b.id.slice(2))}" data-scr-ref-label="${hk(cleanId)}" title="View source of ${hk(cleanId)}" aria-label="View source of ${hk(cleanId)}">${ICONS.code}</button>`
                      : '';
                    return `
                    <div class="zl-row ${canOpen ? 'zl-scr-behind-row' : 'zl-row-static'}" ${canOpen ? `tabindex="0" role="button" data-ref="${hk(b.id)}" title="Click to open ${hk(cleanId)} in the map"` : ''}>
                      <div class="zl-col-4 zl-mono zl-cell-title zl-trunc" title="${hk(cleanId)}">${h(cleanId)}</div>
                      <div class="zl-col-2"><span class="zl-badge muted">${h(b.kind)}</span></div>
                      <div class="zl-col-6 zl-cell-muted"${codeBtn ? ' style="display:flex;align-items:center;justify-content:space-between;gap:8px;"' : ''}>${codeBtn ? `<span>${h(b.note || '')}</span>${codeBtn}` : h(b.note || '')}</div>
                      ${canOpen ? '<span class="zl-row-arrow">→</span>' : ''}
                    </div>`;
                  }).join('')}
                </div>
              </div>
            </section>
          ` : ''}

          ${nextList.length ? `
            <section class="zl-detail-sec">
              <h2>Next screens (${nextList.length})</h2>
              <div class="zl-table-scroll zl-table-compact">
                <div class="zl-table-body">
                  ${nextList.map((nx, idx) => {
                    const matchItem = screenItems.find((x) => x.file && nx.file && x.file === nx.file && (x.raw?.bms_maps || []).length);
                    const canOpen = !!(matchItem || (nx.file && SC.exists('f:' + nx.file)));
                    const codeBtn = cvEnabled && nx.file
                      ? `<button type="button" class="zl-inline-code-btn" data-scr-ref-code="${hk(nx.file)}" data-scr-ref-label="${hk(nx.name || nx.file)}" title="View source of ${hk(nx.file)}" aria-label="View source of ${hk(nx.name || nx.file)}">${ICONS.code}</button>`
                      : '';
                    return `
                    <div class="zl-row ${canOpen ? 'zl-scr-next-row' : 'zl-row-static'}" ${canOpen ? `tabindex="0" role="button" data-nidx="${idx}" title="Click to open ${hk(nx.name)}"` : ''}>
                      <div class="zl-col-4 zl-cell-title">${h(nx.name)}</div>
                      <div class="zl-col-2"><span class="zl-badge blue">${h(nx.how)}</span></div>
                      <div class="zl-col-6 zl-mono zl-cell-muted${codeBtn ? '' : ' zl-trunc'}"${codeBtn ? ' style="display:flex;align-items:center;justify-content:space-between;gap:8px;min-width:0;"' : ` title="${hk(nx.file || '')}"`}>${codeBtn ? `<span class="zl-trunc" title="${hk(nx.file || '')}">${h(nx.file || '')}</span>${codeBtn}` : h(nx.file || '')}</div>
                      ${canOpen ? '<span class="zl-row-arrow">→</span>' : ''}
                    </div>`;
                  }).join('')}
                </div>
              </div>
            </section>
          ` : ''}
        </div>
      `;

      document.getElementById('zl-scr-back')?.addEventListener('click', () => backFn());
      document.getElementById('zl-scr-view-bms')?.addEventListener('click', (ev) => {
        if (m?.file) openCode(m.file, { label: `${m.mapset}.${m.map}`, context: `${mapKindLbl} map · ${m.mapset}.${m.map}`, triggerEl: ev.currentTarget });
      });
      document.getElementById('zl-scr-bms-path')?.addEventListener('click', (ev) => {
        if (m?.file) openCode(m.file, { label: `${m.mapset}.${m.map}`, context: `${mapKindLbl} map · ${m.mapset}.${m.map}`, triggerEl: ev.currentTarget });
      });
      document.getElementById('zl-scr-view-prog')?.addEventListener('click', (ev) => {
        if (it.file) openCode(it.file, { label: it.prog || it.name, context: `Screen program · ${it.name}`, triggerEl: ev.currentTarget });
      });
      document.getElementById('zl-scr-journey')?.addEventListener('click', () => S.playInMap(it.journey));
      document.getElementById('zl-scr-behind')?.addEventListener('click', () => S.showScreenBehind(s));
      document.getElementById('zl-scr-map')?.addEventListener('click', () => S.openInMap('f:' + it.file));
      main.querySelectorAll('[data-scr-ref-code]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.preventDefault();
          ev.stopPropagation();
          openCode(btn.dataset.scrRefCode, { label: btn.dataset.scrRefLabel || '', context: `Screen · ${it.name}`, triggerEl: btn });
        });
      });
      const fitBtn = document.getElementById('zl-bms-fit-btn');
      const bmsVp = document.getElementById('zl-bms-viewport');
      const bmsGrid = document.getElementById('zl-bms-grid');
      if (fitBtn && bmsVp && bmsGrid) {
        let fitted = false;
        let bmsRo = null;
        const stopBmsRo = () => { if (bmsRo) { bmsRo.disconnect(); bmsRo = null; } };
        const applyBmsFit = () => {
          if (!bmsVp.isConnected) { stopBmsRo(); return; }
          bmsGrid.style.transform = '';
          bmsGrid.style.transformOrigin = '';
          bmsGrid.style.marginBottom = '';
          bmsVp.style.overflowX = '';
          if (!fitted) {
            stopBmsRo();
            fitBtn.setAttribute('aria-pressed', 'false');
            fitBtn.textContent = 'Fit width';
            return;
          }
          const pad = parseFloat(getComputedStyle(bmsVp).paddingLeft) + parseFloat(getComputedStyle(bmsVp).paddingRight);
          const avail = Math.max(160, bmsVp.clientWidth - pad - 4);
          const natW = bmsGrid.offsetWidth || 1;
          const natH = bmsGrid.offsetHeight || 0;
          const scale = Math.min(1, avail / natW);
          if (scale < 0.995) {
            bmsGrid.style.transformOrigin = 'top left';
            bmsGrid.style.transform = `scale(${scale.toFixed(4)})`;
            bmsGrid.style.marginBottom = `${-Math.round(natH * (1 - scale))}px`;
            bmsVp.style.overflowX = 'hidden';
          }
          fitBtn.setAttribute('aria-pressed', 'true');
          fitBtn.textContent = '100%';
          if (!bmsRo && typeof ResizeObserver !== 'undefined') {
            bmsRo = new ResizeObserver(() => {
              if (!bmsVp.isConnected) stopBmsRo();
              else if (fitted) applyBmsFit();
            });
            bmsRo.observe(bmsVp);
          }
        };
        fitBtn.addEventListener('click', () => { fitted = !fitted; applyBmsFit(); });
      }
      bindRowActivation(main, '.zl-scr-behind-row', (el) => S.openInMap(el.dataset.ref));
      bindRowActivation(main, '.zl-scr-next-row', (el) => {
        const nx = nextList[+el.dataset.nidx];
        if (!nx) return;
        const matchItem = screenItems.find((x) => x.file && nx.file && x.file === nx.file && (x.raw?.bms_maps || []).length);
        if (matchItem) renderScreenDetail(matchItem, screenItems, backFn);
        else if (nx.file) S.openInMap('f:' + nx.file);
      });

      main.querySelectorAll('#zl-bms-map-pills .zl-filter-pill').forEach((b) => {
        b.addEventListener('click', () => {
          mapIdx = +b.dataset.midx;
          paint();
        });
      });

      const hoverEl = document.getElementById('zl-bms-hover');
      if (m) {
        const showFieldInfo = (cell) => {
          const f = (m.fields || [])[+cell.dataset.fidx];
          if (!f || !hoverEl) return;
          const attrs = (f.a || []).length ? ` · ATTRB=(${f.a.join(',')})` : '';
          const clr = f.clr ? ` · COLOR=${f.clr}` : '';
          hoverEl.textContent = `${f.n} (${f.k}) · row ${f.r}, col ${f.c}, len ${f.l || 1}${attrs}${clr}${cvEnabled ? ' · click to find in source' : ''}`;
        };
        const openFieldInSource = (cell) => {
          const f = (m.fields || [])[+cell.dataset.fidx];
          const targetPath = m.file || it.file;
          if (!f || !f.n || !targetPath) return;
          openCode(targetPath, {
            query: f.n,
            label: `${m.mapset}.${m.map}`,
            context: `${mapKindLbl} field · ${f.n} (${f.k})`,
            triggerEl: cell,
          });
        };
        main.querySelectorAll('.zl-bms-cell.is-named').forEach((cell) => {
          cell.addEventListener('mouseenter', () => showFieldInfo(cell));
          cell.addEventListener('focus', () => showFieldInfo(cell));
          if (cvEnabled) {
            cell.addEventListener('click', (ev) => { ev.stopPropagation(); openFieldInSource(cell); });
            cell.addEventListener('keydown', (ev) => {
              if (ev.key === 'Enter' || ev.key === ' ') {
                ev.preventDefault();
                ev.stopPropagation();
                openFieldInSource(cell);
              }
            });
          }
        });
      }
    }

    paint();
  }

  S.renderScreenDetail = renderScreenDetail;
  S.screen3270 = Object.freeze({ BMS_COLORS, fieldName, fieldText, pieces });
})();
