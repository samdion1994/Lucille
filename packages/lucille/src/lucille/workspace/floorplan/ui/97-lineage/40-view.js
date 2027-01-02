// lucille: Data Lineage interactive view controller, full-screen overlay, and global hooks.
(() => {
  'use strict';

  const L = window.ZL_LINEAGE;
  if (!L) return;
  const {
    SC,
    G,
    h,
    hk,
    stores,
    VIA_LABELS,
    kindMeta,
    computeLineage,
    findStoreIndexByName,
    pickerValue,
    findStoreIndexByPick,
    pickerOptions,
    stepTitle,
    buildSvgDiagram,
    kindBadge,
    evidenceText,
    linCodeBtn,
    renderEdgeTable,
    renderBrowse,
  } = L;

  const U = window.ZL_UTIL || {};
  const breakAtDots = (text) => (U.breakAtDots ? U.breakAtDots(text) : h(text).replace(/\./g, '.<wbr>'));
  const cssEscape = (val) => (U.cssEscape ? U.cssEscape(val) : String(val ?? '').replace(/["\\]/g, '\\$&'));
  const onActivateKey = (el, fn) => U.onActivateKey?.(el, fn);
  const bindDragPan = (scroll) => U.bindDragPan?.(scroll);
  const bindDatalistPicker = (input, opts) => (
    U.bindDatalistPicker ? U.bindDatalistPicker(input, opts) : { cancel: () => {} }
  );

  // ---------- Paging & zoom ----------
  // a page of a table, and the most stores one column of the diagram draws
  const ROWS_PER_PAGE = 50;
  const MAX_PER_COLUMN = 30;
  // the most programs or jobs listed as chips above the diagram (and shown before "+N more")
  const MAX_CHIPS = 40;
  const PREVIEW_CHIPS = 8;
  // auto-fit moderately wide diagrams while keeping text readable
  const AUTO_FIT_MIN = 0.72;
  const MIN_ZOOM = 0.3;
  const MAX_ZOOM = 1.8;

  // ---------- View state ----------
  const state = {
    browsePage: 1,
    browseKey: '',
    upPage: 1,
    downPage: 1,
    pageKey: '',
    selected: null, // store index or null (browse mode)
    query: '',
    kindFilter: 'all',
    direction: 'both', // 'both' | 'upstream' | 'downstream'
    maxDepth: 3,
    zoom: 1,
    userZoomed: false,
    chipsExpanded: { prog: false, job: false },
    full: false, // the diagram fills the window
    history: [], // previous store indices visited
    selectedPair: null, // "s->t" key for edge detail panel
    scrollEdgeDetail: false,
    pendingFocus: null,
  };

  function selectStore(idx, pushHistory = true) {
    if (pushHistory && state.selected !== null && state.selected !== idx) {
      state.history.push(state.selected);
      if (state.history.length > 12) state.history.shift();
    }
    state.selected = idx;
    state.selectedPair = null;
    state.query = idx !== null ? pickerValue(idx) : '';
    state.zoom = 1;
    state.userZoomed = false;
    state.chipsExpanded = { prog: false, job: false };
  }

  function syncLinBodyLock(on) {
    if (typeof document !== 'undefined') {
      document.body?.classList?.toggle?.('zl-lin-scroll-lock', Boolean(on));
    }
  }

  function removeLinOverlay(animate = true) {
    syncLinBodyLock(false);
    const ov = typeof document !== 'undefined' ? document.getElementById?.('zl-lin-overlay') : null;
    if (!ov) return;
    const canAnimate = Boolean(
      animate
      && typeof requestAnimationFrame === 'function'
      && !U.prefersReducedMotion?.()
      && typeof ov.removeAttribute === 'function',
    );
    if (canAnimate) {
      // Drop id immediately so getElementById('zl-lin-overlay') is synchronously null
      // while the visual fade+scale exit finishes.
      ov.removeAttribute('id');
      window.ZL_CODE_VIEWER?.syncOverlayLayer?.();
      ov.classList?.remove?.('is-open');
      ov.classList?.add?.('is-closing');
      let finished = false;
      const onEnd = (ev) => {
        if (ev?.target && ev.target !== ov) return;
        finish();
      };
      const finish = () => {
        if (finished) return;
        finished = true;
        ov.removeEventListener?.('transitionend', onEnd);
        ov.remove?.();
      };
      ov.addEventListener?.('transitionend', onEnd);
      setTimeout(finish, 200);
      return;
    }
    ov.remove?.();
    window.ZL_CODE_VIEWER?.syncOverlayLayer?.();
  }

  // ---------- Main Renderer ----------
  function renderLineage(main, api) {
    // the store list has no diagram: full screen ends; and whatever drew
    // this, a layer no longer wanted comes down here, not in the renderer
    // of one mode (CodeRabbit on PR 196)
    if (state.selected === null) state.full = false;
    if (!state.full) removeLinOverlay(true);
    const counts = {
      all: stores.length,
      dataset: stores.filter((s) => kindMeta(s.kind).group === 'dataset').length,
      vsam: stores.filter((s) => kindMeta(s.kind).group === 'vsam').length,
      db2: stores.filter((s) => kindMeta(s.kind).group === 'db2').length,
      ims: stores.filter((s) => kindMeta(s.kind).group === 'ims').length,
      cics: stores.filter((s) => kindMeta(s.kind).group === 'cics').length,
    };

    const filterPills = [
      ['all', `All (${counts.all})`],
      ['dataset', `Datasets (${counts.dataset})`],
      ['vsam', `VSAM (${counts.vsam})`],
      ['db2', `DB2 (${counts.db2})`],
      ['ims', `IMS (${counts.ims})`],
      ...(counts.cics ? [['cics', `CICS (${counts.cics})`]] : []),
    ].map(([k, lbl]) => `<button type="button" class="zl-filter-pill ${state.kindFilter === k ? 'active' : ''}" data-lin-kind="${k}" aria-pressed="${state.kindFilter === k ? 'true' : 'false'}">${h(lbl)}</button>`).join('');

    const datalistOpts = pickerOptions(state.selected === null ? state.query : '');

    // the diagram's scroll, read before the page is drawn again
    const scrolled = main.querySelector('.zl-lin-scroll');
    if (scrolled && !state.full) state.savedScroll = { key: state.scrollKey, at: [scrolled.scrollLeft, scrolled.scrollTop] };
    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Data Lineage</h1>
            <p>Trace upstream inputs and downstream outputs across datasets, VSAMs, DB2 tables and IMS databases, with mediating programs and jobs</p>
          </div>
          ${state.selected !== null ? `<button type="button" class="zl-back-btn" id="zl-lin-browse">← All stores (${stores.length})</button>` : ''}
        </header>
        <div class="zl-lin-controls">
          <div class="zl-lin-pick">
            <svg class="zl-lin-pick-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>
            <input id="zl-lin-input" type="text" list="zl-lin-datalist" placeholder="Search dataset, VSAM, DB2, IMS…" value="${hk(state.query)}" autocomplete="off" aria-label="Choose or search a data store">
            <datalist id="zl-lin-datalist">${datalistOpts}</datalist>
            <button type="button" class="zl-lin-clear" id="zl-lin-clear" title="Clear" aria-label="Clear"${state.query ? '' : ' hidden'}>×</button>
          </div>
          <div class="zl-lin-seg" role="group" aria-label="Direction">
            <button type="button" class="${state.direction === 'both' ? 'active' : ''}" data-lin-dir="both" aria-pressed="${state.direction === 'both' ? 'true' : 'false'}">Both</button>
            <button type="button" class="${state.direction === 'upstream' ? 'active' : ''}" data-lin-dir="upstream" aria-pressed="${state.direction === 'upstream' ? 'true' : 'false'}">Predecessors</button>
            <button type="button" class="${state.direction === 'downstream' ? 'active' : ''}" data-lin-dir="downstream" aria-pressed="${state.direction === 'downstream' ? 'true' : 'false'}">Successors</button>
          </div>
          <select id="zl-lin-depth" class="zl-lin-select" aria-label="Maximum hops">
            <option value="1" ${state.maxDepth === 1 ? 'selected' : ''}>1 hop</option>
            <option value="2" ${state.maxDepth === 2 ? 'selected' : ''}>2 hops</option>
            <option value="3" ${state.maxDepth === 3 ? 'selected' : ''}>3 hops</option>
            <option value="all" ${state.maxDepth === Infinity ? 'selected' : ''}>All hops</option>
          </select>
        </div>
        ${state.selected === null ? `<div class="zl-filter-bar">${filterPills}</div>` : ''}
        <div id="zl-lin-body"></div>
      </div>`;

    const body = main.querySelector('#zl-lin-body');
    const input = main.querySelector('#zl-lin-input');
    const clearBtn = main.querySelector('#zl-lin-clear');
    const syncClear = () => { if (clearBtn) clearBtn.hidden = !input.value; };
    syncClear();

    function redraw() {
      renderLineage(main, api);
    }

    if (state.selected === null) {
      renderBrowse(body, api, redraw);
    } else {
      renderFocused(body, api, redraw);
    }

    // Bind top controls
    main.querySelector('#zl-lin-browse')?.addEventListener('click', () => {
      state.selected = null;
      state.selectedPair = null;
      state.history = [];
      state.query = '';
      redraw();
    });
    clearBtn?.addEventListener('click', () => {
      state.selected = null;
      state.selectedPair = null;
      state.history = [];
      state.query = '';
      redraw();
      main.querySelector('#zl-lin-input')?.focus();
    });
    // Typing only filters: a name that matches while the user is still
    // typing (APP.DATA on the way to APP.DATA.HISTORY) is not opened, as the
    // redraw would take the focus. A datalist pick, Enter or leaving the
    // field (change) opens it.
    const commit = () => {
      const exact = findStoreIndexByPick(input.value);
      if (exact !== null && state.selected !== exact) {
        selectStore(exact);
        redraw();
      }
    };
    const refreshFilter = () => {
      // the view was drawn again (cleared, a store picked, another view)
      if (!input.isConnected) return;
      const list = main.querySelector('#zl-lin-datalist');
      if (list) list.innerHTML = pickerOptions(input.value);
      if (state.selected === null) renderBrowse(body, api, redraw);
    };
    bindDatalistPicker(input, {
      delay: 150,
      onInput: (val) => {
        state.query = val;
        syncClear();
      },
      canInstantCommit: (val) => {
        const trimmed = String(val || '').trim();
        return Boolean(trimmed && findStoreIndexByPick(trimmed) !== null);
      },
      onCommit: () => {
        commit();
      },
      onFilter: () => {
        refreshFilter();
      },
    });
    main.querySelectorAll('[data-lin-kind]').forEach((b) => {
      b.addEventListener('click', () => {
        state.kindFilter = b.dataset.linKind;
        redraw();
      });
    });
    main.querySelectorAll('[data-lin-dir]').forEach((b) => {
      b.addEventListener('click', () => {
        state.direction = b.dataset.linDir;
        state.zoom = 1;
        state.userZoomed = false;
        redraw();
      });
    });
    main.querySelector('#zl-lin-depth').addEventListener('change', (ev) => {
      // "All hops" has no limit: the visited stores end the walk
      state.maxDepth = ev.target.value === 'all' ? Infinity : Math.max(1, parseInt(ev.target.value, 10) || 3);
      state.zoom = 1;
      state.userZoomed = false;
      redraw();
    });
  }

  // the last walk, kept while the store, direction and hops stay the same
  // (moving between pages of its tables walks nothing again)
  let walked = { key: '', res: null };
  // Esc leaves full screen: the shell's capture-phase key guard calls this
  // first (a listener here would never see Esc) and stops the key when it
  // answers true
  let leaveFull = null;

  function hasCodeViewer() {
    if (window.FLOORPLAN_FEATURES && typeof window.FLOORPLAN_FEATURES.codeViewer === 'boolean') {
      return window.FLOORPLAN_FEATURES.codeViewer;
    }
    return typeof window.ZL_OPEN_CODE === 'function';
  }

  function renderFocused(body, api, redraw) {
    const codeViewerOn = hasCodeViewer();
    ensureLinCodeSyncListener();
    const center = stores[state.selected];
    const viewKey = `${state.selected}|${state.direction}|${state.maxDepth}`;
    if (walked.key !== viewKey) walked = { key: viewKey, res: computeLineage(state.selected, state.direction, state.maxDepth) };
    if (state.pageKey !== viewKey) {
      state.pageKey = viewKey;
      state.upPage = 1;
      state.downPage = 1;
    }
    const res = walked.res;
    const { grouped, svg, hidden, width, height, centerPos } = buildSvgDiagram(res);
    const allEdges = [...res.up.edges, ...res.down.edges].map((x) => x.edge);

    // Distinct mediating programs and jobs
    const progMap = new Map();
    const jobMap = new Map();
    for (const e of allEdges) {
      if (e.p && !progMap.has(e.p)) progMap.set(e.p, e.pf || '');
      if (e.j && !jobMap.has(e.j)) jobMap.set(e.j, e.jf || '');
    }

    const trailHtml = state.history.length
      ? `<div class="zl-lin-trail"><span>Path:</span>${state.history.map((idx, i) => `<button type="button" data-trail-i="${i}">${h(stores[idx].name)}</button><span>→</span>`).join('')}<span class="zl-mono" style="color:var(--text)">${h(center.name)}</span></div>`
      : '';

    const SPLIT_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2"/><line x1="12" y1="4" x2="12" y2="20"/></svg>';
    const SEQ_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="6" y1="4" x2="6" y2="20"/><line x1="18" y1="4" x2="18" y2="20"/><path d="M6 8h11m-3-3 3 3-3 3"/><path d="M18 16H7m3-3-3 3 3 3"/></svg>';
    const cleanRefPath = (ref) => String(ref || '').replace(/^f:/, '').replace(/\\/g, '/').replace(/^\.?\//, '').trim();

    const findDbdPath = (dbdName) => {
      if (!dbdName) return '';
      const want = String(dbdName).trim().toUpperCase();
      for (const r of G.devres || []) {
        if (r && r.kind === 'ims_segment' && String(r.schema?.database || '').toUpperCase() === want) {
          const p = r.schema?.source || r.file || '';
          if (p) return p;
        }
      }
      for (const f of G.files || []) {
        if (!f || !f.p) continue;
        const stem = String(f.name || f.p.split('/').pop().replace(/\.[^.]+$/, '')).toUpperCase();
        if (stem === want && (f.kind === 'dbd' || String(f.l || '').toUpperCase() === 'DBD' || /\.dbd$/i.test(f.p))) {
          return f.p;
        }
      }
      return '';
    };
    const findStoreSchema = (st) => {
      if (!st) return null;
      const upper = String(st.name || '').toUpperCase();
      const ds = (G.datasets || []).find((d) => d && String(d.name || '').toUpperCase() === upper);
      const firstLayout = ds?.layouts?.find((l) => l?.source?.path);
      if (firstLayout?.source?.path) {
        return {
          path: cleanRefPath(firstLayout.source.path),
          line: firstLayout.source.line || 0,
          label: firstLayout.source.member || firstLayout.source.path.split('/').pop(),
          ctx: `Copybook · ${st.name}`,
          btnLabel: 'View layout',
        };
      }
      const dot = upper.lastIndexOf('.');
      const segName = dot > 0 ? upper.slice(dot + 1) : upper;
      const dbdHint = String(st.dbd || (dot > 0 ? upper.slice(0, dot) : '')).toUpperCase();
      for (const dr of G.devres || []) {
        if (!dr) continue;
        const drName = String(dr.name || '').toUpperCase();
        const isDb2Match = st.kind === 'db2_table' && dr.kind === 'db2_table' && drName === upper;
        const isImsMatch = (st.kind === 'ims_segment' || st.kind === 'ims_db') && dr.kind === 'ims_segment'
          && (drName === upper || drName === segName)
          && (!dbdHint || !dr.schema?.database || String(dr.schema.database).toUpperCase() === dbdHint);
        if (isDb2Match || isImsMatch) {
          const p = dr.schema?.source || dr.file || '';
          if (p) {
            return {
              path: cleanRefPath(p),
              line: 0,
              label: dr.name,
              ctx: `${isDb2Match ? 'DB2 DDL' : 'IMS DBD'} · ${dr.name}`,
              btnLabel: isDb2Match ? 'View DDL' : 'View DBD',
            };
          }
        }
      }
      if (st.dbd) {
        const dp = findDbdPath(st.dbd);
        if (dp) {
          return {
            path: cleanRefPath(dp),
            line: 0,
            label: st.dbd,
            ctx: `IMS DBD · ${st.dbd}`,
            btnLabel: 'View DBD',
          };
        }
      }
      return null;
    };

    const resolveLineageEdgeContract = (edgeList) => {
      if (!Array.isArray(edgeList) || !edgeList.length) return null;
      // 1. JCL <-> Program contract split
      for (const e of edgeList) {
        const jp = cleanRefPath(e.jf);
        const pp = cleanRefPath(e.pf);
        if (jp && pp && jp !== pp) {
          const jLbl = e.j ? `${e.j}${e.st ? '.' + e.st : ''}` : jp.split('/').pop();
          const pLbl = e.p || pp.split('/').pop();
          return {
            leftPath: jp,
            rightPath: pp,
            kind: 'jcl',
            target: e.p || e.st || '',
            leftLabel: jLbl,
            rightLabel: pLbl,
            title: `${jLbl} ↔ ${pLbl}`,
          };
        }
      }
      // 2. Program <-> Dataset/DDL/Copybook contract split
      for (const e of edgeList) {
        const pp = cleanRefPath(e.pf);
        if (!pp) continue;
        const dstStore = stores[e.t];
        const srcStore = stores[e.s];
        const schemaDst = findStoreSchema(dstStore);
        const schemaSrc = schemaDst ? null : findStoreSchema(srcStore);
        const schema = schemaDst || schemaSrc || findStoreSchema(center);
        const st = schemaDst ? dstStore : (schemaSrc ? srcStore : center);
        if (schema?.path && schema.path !== pp) {
          const pLbl = e.p || pp.split('/').pop();
          return {
            leftPath: pp,
            rightPath: schema.path,
            rightLine: schema.line || 0,
            kind: 'data',
            target: st?.name || schema.label || '',
            leftLabel: pLbl,
            rightLabel: schema.label || st?.name || '',
            title: `${pLbl} ↔ ${st?.name || schema.label}`,
          };
        }
      }
      // 3. Job <-> Dataset/DDL/Copybook contract split
      for (const e of edgeList) {
        const jp = cleanRefPath(e.jf);
        if (!jp) continue;
        const dstStore = stores[e.t];
        const srcStore = stores[e.s];
        const schema = findStoreSchema(dstStore) || findStoreSchema(srcStore) || findStoreSchema(center);
        const st = findStoreSchema(dstStore) ? dstStore : (findStoreSchema(srcStore) ? srcStore : center);
        if (schema?.path && schema.path !== jp) {
          const jLbl = e.j ? `${e.j}${e.st ? '.' + e.st : ''}` : jp.split('/').pop();
          return {
            leftPath: jp,
            rightPath: schema.path,
            rightLine: schema.line || 0,
            kind: 'data',
            target: st?.name || schema.label || '',
            leftLabel: jLbl,
            rightLabel: schema.label || st?.name || '',
            title: `${jLbl} ↔ ${st?.name || schema.label}`,
          };
        }
      }
      // 4. Pair two distinct files involved in the grouped edges
      const uniq = [];
      for (const e of edgeList) {
        for (const [ref, lbl] of [[e.pf, e.p], [e.jf, e.j]]) {
          const p = cleanRefPath(ref);
          if (p && !uniq.some((u) => u.path === p)) uniq.push({ path: p, label: lbl || p.split('/').pop() });
        }
      }
      if (uniq.length >= 2) {
        return {
          leftPath: uniq[0].path,
          rightPath: uniq[1].path,
          kind: 'data',
          target: center.name,
          leftLabel: uniq[0].label,
          rightLabel: uniq[1].label,
          title: `${uniq[0].label} ↔ ${uniq[1].label}`,
        };
      }
      return null;
    };

    const findWriterReaderContract = () => {
      const writers = [];
      const readers = [];
      const pushUniq = (arr, ref, label) => {
        const p = cleanRefPath(ref);
        if (!p || arr.some((x) => x.path === p)) return;
        arr.push({ path: p, label: label || p.split('/').pop() });
      };
      for (const e of (L.inEdges?.get(state.selected) || [])) {
        if (e.pf) pushUniq(writers, e.pf, e.p);
      }
      for (const e of (L.outEdges?.get(state.selected) || [])) {
        if (e.pf) pushUniq(readers, e.pf, e.p);
      }
      const upper = String(center.name || '').toUpperCase();
      const ds = (G.datasets || []).find((d) => d && String(d.name || '').toUpperCase() === upper);
      const fileByStem = new Map((G.files || []).map((f) => [String(f.name || '').toUpperCase(), f.p]));
      const resolveEntry = (entry) => {
        if (!entry) return null;
        if (typeof entry === 'string') {
          const cleaned = cleanRefPath(entry);
          if (cleaned.includes('/') || cleaned.includes('.')) return { path: cleaned, label: cleaned.split('/').pop() };
          const mapped = fileByStem.get(cleaned.toUpperCase());
          return mapped ? { path: mapped, label: cleaned } : null;
        }
        const ref = entry.file || entry.path || entry.ref || entry.f || '';
        const lbl = entry.program || entry.name || entry.label || '';
        const p = cleanRefPath(ref) || (lbl ? fileByStem.get(String(lbl).toUpperCase()) || '' : '');
        return p ? { path: p, label: lbl || p.split('/').pop() } : null;
      };
      for (const w of ds?.writers || []) {
        const r = resolveEntry(w);
        if (r) pushUniq(writers, r.path, r.label);
      }
      for (const rd of ds?.readers || []) {
        const r = resolveEntry(rd);
        if (r) pushUniq(readers, r.path, r.label);
      }
      if (!writers.length || !readers.length) return null;
      let pair = null;
      for (const w of writers) {
        for (const r of readers) {
          if (w.path !== r.path) { pair = [w, r]; break; }
        }
        if (pair) break;
      }
      if (!pair) pair = [writers[0], readers[0]];
      return {
        leftPath: pair[0].path,
        rightPath: pair[1].path,
        kind: 'data',
        target: center.name,
        leftLabel: `${pair[0].label} (Writer)`,
        rightLabel: `${pair[1].label} (Reader)`,
        title: `${center.name} · Writer ↔ Reader`,
      };
    };

    const selectedEdgeContract = (codeViewerOn && state.selectedPair && grouped.has(state.selectedPair))
      ? resolveLineageEdgeContract(grouped.get(state.selectedPair).list)
      : null;

    const edgeDetailHtml = (() => {
      if (!state.selectedPair || !grouped.has(state.selectedPair)) return '';
      const g = grouped.get(state.selectedPair);
      const src = stores[g.s];
      const dst = stores[g.t];
      const n = `${g.list.length} ${g.list.length === 1 ? 'link' : 'links'}`;
      // a step box: what the program and job step read and write
      const title = g.step
        ? `${stepTitle(g.step.first)}${g.step.first.j ? ` in ${g.step.first.j}${g.step.first.st ? '.' + g.step.first.st : ''}` : ''}: ${g.step.ins.size} in, ${g.step.outs.size} out (${n})`
        : `${src.name} → ${dst.name} (${n})`;
      const fromTo = (e) => g.step
        ? `<td data-label="From → To"><button type="button" class="zl-lin-link" data-center-idx="${e.s}">${breakAtDots(stores[e.s].name)}</button> → <button type="button" class="zl-lin-link" data-center-idx="${e.t}">${breakAtDots(stores[e.t].name)}</button></td>`
        : '';
      const splitBtnHtml = selectedEdgeContract
        ? `<button type="button" class="zl-lin-contract-btn" id="zl-lin-edge-contract" title="${hk('Compare ' + (selectedEdgeContract.title || 'contract'))}">${SPLIT_ICON}<span>Open Contract Split</span></button>`
        : '';
      return `<div class="zl-lin-edge-detail">
        <h4><span>${breakAtDots(title)}</span><span class="zl-lin-edge-acts">${splitBtnHtml}<button type="button" class="zl-lin-link" id="zl-lin-edge-close">Close</button></span></h4>
        <div class="zl-lin-tbl-wrap"><table class="zl-lin-tbl">
          <thead><tr>${g.step ? '<th>From → To</th>' : ''}<th>Program</th><th>Job / Step</th><th>Via</th><th>Evidence</th></tr></thead>
          <tbody>${g.list.map((e) => {
            const pCode = (codeViewerOn && e.pf) ? linCodeBtn(e.pf, e.p, { context: `Lineage · ${stores[e.s].name} → ${stores[e.t].name}` }) : '';
            const jLbl = e.j ? e.j + (e.st ? '.' + e.st : '') : '';
            const jCode = (codeViewerOn && e.jf) ? linCodeBtn(e.jf, jLbl, { query: e.st || '', context: `Lineage · ${jLbl}` }) : '';
            const pMain = e.pf && SC.exists(e.pf)
              ? `<button type="button" class="zl-lin-link" data-open-ref="${hk(e.pf)}">${h(e.p)}</button>`
              : `<span class="zl-mono">${h(e.p || '—')}</span>`;
            const jMain = e.jf && SC.exists(e.jf)
              ? `<button type="button" class="zl-lin-link" data-open-ref="${hk(e.jf)}">${h(jLbl)}</button>`
              : `<span class="zl-mono">${h(jLbl || '—')}</span>`;
            return `<tr>${fromTo(e)}
            <td data-label="Program">${pCode ? `<span class="zl-lin-ref-wrap">${pMain}${pCode}</span>` : pMain}</td>
            <td data-label="Job / Step">${jCode ? `<span class="zl-lin-ref-wrap">${jMain}${jCode}</span>` : jMain}</td>
            <td data-label="Via">${h(VIA_LABELS[e.v] || e.v)}</td>
            <td data-label="Evidence" class="zl-mono">${h(evidenceText(e) || '—')}</td>
          </tr>`;
          }).join('')}</tbody>
        </table></div>
      </div>`;
    })();

    const chipRow = (label, map, groupKey) => {
      if (!map.size) return '';
      const list = [...map.entries()].sort((a, b) => a[0].localeCompare(b[0]));
      const expanded = !!state.chipsExpanded[groupKey];
      const chips = list.slice(0, MAX_CHIPS).map(([name, ref], i) => {
        const extra = i >= PREVIEW_CHIPS ? ' zl-lin-chip-extra' : '';
        const codeBtn = (codeViewerOn && ref) ? linCodeBtn(ref, name, { context: `Lineage · ${center.name}` }) : '';
        const mainChip = ref && SC.exists(ref)
          ? `<button type="button" class="zl-lin-chip" data-open-ref="${hk(ref)}" title="Open ${hk(name)} on map">${h(name)}</button>`
          : `<span class="zl-lin-chip inert">${h(name)}</span>`;
        if (!codeBtn) return ref && SC.exists(ref)
          ? `<button type="button" class="zl-lin-chip${extra}" data-open-ref="${hk(ref)}" title="Open ${hk(name)} on map">${h(name)}</button>`
          : `<span class="zl-lin-chip inert${extra}">${h(name)}</span>`;
        return `<span class="zl-lin-chip-group${extra}">${mainChip}${codeBtn}</span>`;
      }).join('');
      const rest = list.length - MAX_CHIPS;
      const moreNote = rest > 0 ? `<span class="zl-cell-muted zl-lin-chip-extra" style="font-size:12px">+${rest.toLocaleString()} more in the tables below</span>` : '';
      const hiddenCount = list.length - PREVIEW_CHIPS;
      const toggleBtn = hiddenCount > 0
        ? `<button type="button" class="zl-lin-chip-toggle" data-chip-toggle="${groupKey}" data-more-count="${hiddenCount}" aria-expanded="${expanded ? 'true' : 'false'}">${expanded ? 'Show less' : `+${hiddenCount.toLocaleString()} more`}</button>`
        : '';
      return `<div class="zl-lin-chip-row${expanded ? ' expanded' : ''}" data-chip-group="${groupKey}">
        <span class="zl-lin-chip-lbl">${h(label)} (${list.length})</span>${chips}${moreNote}${toggleBtn}
      </div>`;
    };
    const chipsHtml = (progMap.size || jobMap.size) ? `
      <div class="zl-lin-chips">
        ${chipRow('Programs', progMap, 'prog')}
        ${chipRow('Jobs', jobMap, 'job')}
      </div>` : '';

    const canvasHtml = `
      <div class="zl-lin-canvas-card${state.full ? ' full' : ''}">
        <div class="zl-lin-canvas-bar">
          <span class="zl-lin-canvas-hint"><span class="zl-lin-legend"><span><i style="border:1px solid rgba(198,208,245,.4);background:var(--surface, #292c3c)"></i>File / table</span><span><i style="border:1px solid #ef9f76;background:rgba(239,159,118,.12)"></i>Program · job step</span></span> · Click a file or table to re-center, a program box for its evidence${codeViewerOn ? ' · Shift+Click for Contract Split' : ''} · Drag to move${hidden ? ` · ${hidden.toLocaleString()} ${hidden === 1 ? 'store' : 'stores'} left out of the diagram (at most ${MAX_PER_COLUMN} per column)` : ''}</span>
          <div class="zl-lin-zoom">
            <button type="button" id="zl-lin-zout" title="Zoom out" aria-label="Zoom out">−</button>
            <button type="button" id="zl-lin-zfit" class="zl-lin-zpct" title="Reset zoom to 100%" aria-label="Reset zoom to 100%"><span>${Math.round(state.zoom * 100)}%</span></button>
            <button type="button" id="zl-lin-zin" title="Zoom in" aria-label="Zoom in">+</button>
            <button type="button" id="zl-lin-zwhole" title="Zoom to show the whole diagram">Fit</button>
            <button type="button" id="zl-lin-full" title="${state.full ? 'Leave full screen (Esc)' : 'Show the diagram full screen'}">${state.full ? '✕ Exit full screen' : '⛶ Full screen'}</button>
          </div>
        </div>
        <div class="zl-lin-scroll">${svg}</div>
        ${edgeDetailHtml}
      </div>`;

    // keep where the diagram was scrolled when the same walk is drawn again
    // full screen: the layer outlives the redraw; else what renderLineage
    // read before it drew the page again
    const layer = document.getElementById('zl-lin-overlay');
    const oldScroll = layer && state.full ? layer.querySelector('.zl-lin-scroll') : null;
    const saved = state.savedScroll;
    state.savedScroll = null;
    let keep = null;
    if (state.scrollKey === viewKey) {
      if (oldScroll) keep = [oldScroll.scrollLeft, oldScroll.scrollTop];
      else if (saved && saved.key === viewKey) keep = saved.at;
    }
    state.scrollKey = viewKey;

    const dbdPath = (codeViewerOn && center.dbd) ? findDbdPath(center.dbd) : '';
    const centerSchema = codeViewerOn ? findStoreSchema(center) : null;
    const writerReaderContract = codeViewerOn ? findWriterReaderContract() : null;
    const dbdBadgeHtml = center.dbd
      ? (dbdPath
        ? `<button type="button" class="zl-lin-chip" data-lin-code="${hk(dbdPath)}" data-lin-label="${hk(center.dbd)}" data-lin-ctx="${hk(`IMS DBD · ${center.dbd}`)}" title="View DBD source (${hk(dbdPath)})">DBD <b>${h(center.dbd)}</b></button>`
        : `<span class="zl-lin-stat">DBD <b>${h(center.dbd)}</b></span>`)
      : '';

    body.innerHTML = `
      ${trailHtml}
      <div class="zl-lin-hero">
        <div class="zl-lin-hero-title">
          ${kindBadge(center.kind)}
          <h2>${breakAtDots(center.name)}</h2>
          ${dbdBadgeHtml}
          ${center.cics_files?.length ? `<span class="zl-lin-stat">CICS <b>${h(center.cics_files.join(', '))}</b></span>` : ''}
        </div>
        <div class="zl-lin-stats">
          <span class="zl-lin-stat"><b>${res.up.nodes.length}</b> predecessor${res.up.nodes.length === 1 ? '' : 's'}</span>
          <span class="zl-lin-stat"><b>${res.down.nodes.length}</b> successor${res.down.nodes.length === 1 ? '' : 's'}</span>
          <span class="zl-lin-stat"><b>${progMap.size}</b> program${progMap.size === 1 ? '' : 's'}</span>
          <span class="zl-lin-stat"><b>${jobMap.size}</b> job${jobMap.size === 1 ? '' : 's'}</span>
          ${res.cycles.length ? `<span class="zl-lin-cycle" title="Cycle detected and guarded during traversal">Cycle (${res.cycles.length})</span>` : ''}
          ${writerReaderContract ? `<button type="button" class="zl-lin-contract-btn" id="zl-lin-compare-wr" title="${hk('Compare ' + writerReaderContract.leftLabel + ' ↔ ' + writerReaderContract.rightLabel)}">${SPLIT_ICON}<span>Compare Writer ↔ Reader</span></button>` : ''}
          ${codeViewerOn ? `<button type="button" class="zl-back-btn zl-lin-seq-btn" id="zl-lin-open-seq" title="${hk('Open sequence diagram for ' + center.name)}">${SEQ_ICON}<span>Sequence</span></button>` : ''}
          ${centerSchema ? `<button type="button" class="zl-back-btn" data-lin-code="${hk(centerSchema.path)}" data-lin-line="${hk(String(centerSchema.line || 1))}" data-lin-label="${hk(centerSchema.label)}" data-lin-ctx="${hk(centerSchema.ctx)}" title="View source (${hk(centerSchema.path)})">${h(centerSchema.btnLabel)}</button>` : ''}
          ${center.ref && SC.exists(center.ref) ? `<button type="button" class="zl-back-btn" id="zl-lin-open-map">Show on map →</button>` : ''}
        </div>
      </div>
      ${chipsHtml}
      ${state.full ? '<div class="zl-lin-note">The diagram is shown full screen: press Esc or Exit full screen to come back.</div>' : canvasHtml}
      ${state.direction !== 'downstream' ? renderEdgeTable('Predecessors (Upstream Inputs)', res.up.edges, `No upstream input datasets or databases feed ${center.name}.`, api, 'zl-lin-up-pager', state.upPage) : ''}
      ${state.direction !== 'upstream' ? renderEdgeTable('Successors (Downstream Outputs)', res.down.edges, `No downstream datasets or databases are created from ${center.name}.`, api, 'zl-lin-down-pager', state.downPage) : ''}
    `;

    // Full screen: the diagram moves to a layer over the whole page (the
    // view's own box may not reach over the sidebar)
    let overlay = document.getElementById('zl-lin-overlay');
    const activeEl = document.activeElement;
    const wasInOverlay = Boolean(state.full && overlay && activeEl && overlay.contains?.(activeEl));
    const activeOverlayId = wasInOverlay ? (activeEl.id || '') : '';
    const activeEdgePair = wasInOverlay ? String(activeEl.dataset?.edgePair ?? activeEl.getAttribute?.('data-edge-pair') ?? '') : '';
    const activeNodeIdx = wasInOverlay ? String(activeEl.dataset?.nodeIdx ?? activeEl.getAttribute?.('data-node-idx') ?? '') : '';
    if (state.full) {
      if (!overlay) {
        overlay = document.createElement('div');
        overlay.id = 'zl-lin-overlay';
        overlay.className = 'zl-lin-overlay';
        overlay.setAttribute?.('role', 'dialog');
        overlay.setAttribute?.('aria-modal', 'true');
        overlay.setAttribute?.('aria-label', 'Data Lineage Diagram');
        overlay.addEventListener('keydown', (ev) => {
          if (ev.key !== 'Tab') return;
          const focusables = [...overlay.querySelectorAll(
            'button:not([disabled]):not([hidden]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
          )].filter((el) => {
            if (el.hidden || el.disabled) return false;
            if (typeof el.getBoundingClientRect === 'function') {
              const r = el.getBoundingClientRect();
              return r.width > 0 || r.height > 0;
            }
            return true;
          });
          if (!focusables.length) return;
          const first = focusables[0];
          const last = focusables[focusables.length - 1];
          const active = document.activeElement;
          if (ev.shiftKey) {
            if (active === first || !overlay.contains?.(active)) {
              ev.preventDefault();
              last.focus?.();
            }
          } else if (active === last || !overlay.contains?.(active)) {
            ev.preventDefault();
            first.focus?.();
          }
        });
        document.body.appendChild(overlay);
        if (typeof requestAnimationFrame === 'function' && !U.prefersReducedMotion?.()) {
          requestAnimationFrame(() => {
            if (overlay && overlay.id === 'zl-lin-overlay') overlay.classList?.add?.('is-open');
          });
        } else {
          overlay.classList?.add?.('is-open');
        }
      }
      syncLinBodyLock(true);
      overlay.innerHTML = canvasHtml;
    } else if (overlay) {
      removeLinOverlay(true);
      overlay = null;
    }
    const roots = overlay ? [body, overlay] : [body];
    const $ = (sel) => roots.map((r) => r.querySelector(sel)).find(Boolean) || null;
    const $$ = (sel) => roots.flatMap((r) => [...r.querySelectorAll(sel)]);

    // Bind the table pagers: the redraw keeps the table in view
    const pageTo = (id, set) => api.bindPager(body, id, (n) => {
      set(n);
      redraw();
      document.getElementById(id)?.closest('section')?.scrollIntoView({ block: 'start' });
    });
    pageTo('zl-lin-up-pager', (n) => { state.upPage = n; });
    pageTo('zl-lin-down-pager', (n) => { state.downPage = n; });
    // Bind collapsible Programs/Jobs chip rows
    $$('[data-chip-toggle]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const key = btn.dataset.chipToggle;
        const next = !state.chipsExpanded[key];
        state.chipsExpanded[key] = next;
        const row = btn.closest?.('.zl-lin-chip-row');
        if (row) row.classList.toggle('expanded', next);
        btn.setAttribute?.('aria-expanded', next ? 'true' : 'false');
        const more = Number(btn.dataset.moreCount || 0);
        btn.textContent = next ? 'Show less' : `+${more.toLocaleString()} more`;
      });
    });
    const emitLinDiagramSync = (detail) => {
      if (typeof window.dispatchEvent !== 'function' || typeof CustomEvent !== 'function') return;
      window.dispatchEvent(new CustomEvent('zl-diagram-sync', { detail }));
    };
    let linSyncEmitted = false;
    const clearLinHoverSync = () => {
      if (linSyncEmitted) {
        linSyncEmitted = false;
        emitLinDiagramSync({ active: false });
      }
    };

    // Bind SVG nodes (re-center + hover sync when code viewer is enabled)
    $$('[data-node-idx]').forEach((el) => {
      const activate = () => {
        const idx = +el.dataset.nodeIdx;
        if (idx !== state.selected) {
          selectStore(idx);
          redraw();
        }
      };
      el.addEventListener('click', activate);
      onActivateKey(el, activate);
      if (codeViewerOn) {
        el.addEventListener('mouseenter', () => {
          if (!hasCodeViewer() || !window.ZL_CODE_VIEWER?.isOpen?.()) return;
          const idx = +el.dataset.nodeIdx;
          const st = stores[idx];
          if (!st) return;
          const sc = findStoreSchema(st);
          linSyncEmitted = true;
          emitLinDiagramSync({
            active: true,
            path: sc?.path || '',
            target: st.name,
            storeName: st.name,
            kind: 'data',
          });
        });
        el.addEventListener('mouseleave', clearLinHoverSync);
      }
    });
    // Bind SVG edges (inspect pair / Shift+Click Contract Split / hover sync) and sync hover across split cycle wire/pill layers
    const backEdgesByPair = new Map();
    $$('[data-edge-pair]').forEach((el) => {
      const activate = (ev) => {
        const pair = el.dataset.edgePair;
        if (codeViewerOn && ev?.shiftKey && grouped.has(pair)) {
          const contract = resolveLineageEdgeContract(grouped.get(pair).list);
          if (contract && typeof window.ZL_OPEN_CONTRACT === 'function') {
            ev.preventDefault?.();
            ev.stopPropagation?.();
            window.ZL_OPEN_CONTRACT({ ...contract, triggerEl: el });
            return;
          }
        }
        const opening = state.selectedPair !== pair;
        state.selectedPair = opening ? pair : null;
        if (opening && !state.full) state.scrollEdgeDetail = true;
        redraw();
      };
      el.addEventListener('click', activate);
      onActivateKey(el, activate);
      if (codeViewerOn) {
        el.addEventListener('mouseenter', () => {
          if (!hasCodeViewer() || !window.ZL_CODE_VIEWER?.isOpen?.()) return;
          const pair = el.dataset.edgePair;
          const g = grouped.get(pair);
          const first = g?.list?.[0] || {};
          const contract = g ? resolveLineageEdgeContract(g.list) : null;
          const progPath = cleanRefPath(first.pf || el.dataset.progPath || '');
          const jobPath = cleanRefPath(first.jf || el.dataset.jobPath || '');
          const dstStore = first.t !== undefined ? stores[first.t]?.name : '';
          const srcStore = first.s !== undefined ? stores[first.s]?.name : '';
          linSyncEmitted = true;
          emitLinDiagramSync({
            active: true,
            path: progPath || jobPath || '',
            fromPath: contract?.leftPath || jobPath || progPath || '',
            toPath: contract?.rightPath || progPath || '',
            target: first.p || first.j || dstStore || srcStore || '',
            storeName: dstStore || srcStore || center.name,
            kind: contract?.kind || (jobPath && progPath ? 'jcl' : 'data'),
          });
        });
        el.addEventListener('mouseleave', clearLinHoverSync);
      }
    });
    $$('.zl-lin-edge-g.back[data-edge-pair]').forEach((el) => {
      const pair = el.dataset.edgePair;
      if (!backEdgesByPair.has(pair)) backEdgesByPair.set(pair, []);
      backEdgesByPair.get(pair).push(el);
    });
    for (const pairEls of backEdgesByPair.values()) {
      if (pairEls.length < 2) continue;
      for (const el of pairEls) {
        el.addEventListener('mouseenter', () => pairEls.forEach((x) => x.classList.add('hovered')));
        el.addEventListener('mouseleave', () => pairEls.forEach((x) => x.classList.remove('hovered')));
      }
    }
    if (codeViewerOn) {
      $('#zl-lin-edge-contract')?.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        if (!selectedEdgeContract || typeof window.ZL_OPEN_CONTRACT !== 'function') return;
        window.ZL_OPEN_CONTRACT({ ...selectedEdgeContract, triggerEl: ev.currentTarget });
      });
      $('#zl-lin-compare-wr')?.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        if (!writerReaderContract || typeof window.ZL_OPEN_CONTRACT !== 'function') return;
        window.ZL_OPEN_CONTRACT({ ...writerReaderContract, triggerEl: ev.currentTarget });
      });
      $('#zl-lin-open-seq')?.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        if (typeof window.ZL_OPEN_SEQUENCE !== 'function') return;
        window.ZL_OPEN_SEQUENCE({
          store: center.id ?? center.name,
          name: center.name,
          triggerEl: ev.currentTarget,
        });
      });
    }
    $('#zl-lin-edge-close')?.addEventListener('click', () => {
      state.selectedPair = null;
      redraw();
    });
    // Bind breadcrumb trail
    $$('[data-trail-i]').forEach((el) => {
      el.addEventListener('click', () => {
        const pos = +el.dataset.trailI;
        const target = state.history[pos];
        state.history = state.history.slice(0, pos);
        selectStore(target, false);
        redraw();
      });
    });
    // Bind table store links & map links
    $$('[data-center-idx]').forEach((el) => {
      el.addEventListener('click', () => {
        selectStore(+el.dataset.centerIdx);
        redraw();
      });
    });
    // the map opens under the full-screen layer: leave it first
    const openInMap = (ref) => {
      if (state.full) {
        state.full = false;
        removeLinOverlay(false);
        window.ZL_CODE_VIEWER?.syncOverlayLayer?.();
      }
      api.openInMap(ref);
    };
    $$('[data-open-ref]').forEach((el) => {
      el.addEventListener('click', () => openInMap(el.dataset.openRef));
    });
    if (codeViewerOn) {
      $$('[data-lin-code]').forEach((el) => {
        el.addEventListener('click', (ev) => {
          ev.preventDefault();
          ev.stopPropagation();
          const openCode = api?.openCode || window.ZL_OPEN_CODE;
          if (!openCode) return;
          const opts = {
            label: el.dataset.linLabel || '',
            context: el.dataset.linCtx || '',
            triggerEl: el,
          };
          if (el.dataset.linLine) opts.line = +el.dataset.linLine || 1;
          if (el.dataset.linQuery) opts.query = el.dataset.linQuery;
          openCode(el.dataset.linCode, opts);
        });
      });
    }
    $('#zl-lin-open-map')?.addEventListener('click', () => openInMap(center.ref));
    const scroll = $('.zl-lin-scroll');
    const getScrollPadding = () => {
      const cs = scroll && typeof getComputedStyle === 'function' ? getComputedStyle(scroll) : null;
      const left = Number.isFinite(parseFloat(cs?.paddingLeft)) ? parseFloat(cs.paddingLeft) : 18;
      const right = Number.isFinite(parseFloat(cs?.paddingRight)) ? parseFloat(cs.paddingRight) : left;
      const top = Number.isFinite(parseFloat(cs?.paddingTop)) ? parseFloat(cs.paddingTop) : 20;
      const bottom = Number.isFinite(parseFloat(cs?.paddingBottom)) ? parseFloat(cs.paddingBottom) : top;
      return { left, right, top, bottom };
    };
    const applyZoom = (nextZoom, clientX, clientY, resetScroll = false) => {
      const clamped = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, +nextZoom.toFixed(2)));
      const prevZoom = state.zoom;
      state.userZoomed = true;
      state.zoom = clamped;
      const svgEl = scroll?.querySelector?.('svg');
      if (svgEl && typeof svgEl.setAttribute === 'function') {
        if (clamped === prevZoom && !resetScroll) return;
        const pad = getScrollPadding();
        const rect = typeof scroll.getBoundingClientRect === 'function' ? scroll.getBoundingClientRect() : null;
        const localX = rect && typeof clientX === 'number' ? clientX - rect.left : (scroll.clientWidth || 0) / 2;
        const localY = rect && typeof clientY === 'number' ? clientY - rect.top : (scroll.clientHeight || 0) / 2;
        const prevScaledW = Math.round(width * prevZoom);
        const prevOffX = Math.max(pad.left, Math.round(((scroll.clientWidth || 0) - prevScaledW) / 2));
        const docX = (scroll.scrollLeft + localX - prevOffX) / prevZoom;
        const docY = (scroll.scrollTop + localY - pad.top) / prevZoom;

        svgEl.setAttribute('width', String(Math.round(width * clamped)));
        svgEl.setAttribute('height', String(Math.round(height * clamped)));
        const pctSpan = $('#zl-lin-zfit span');
        if (pctSpan) pctSpan.textContent = `${Math.round(clamped * 100)}%`;

        if (resetScroll) {
          scroll.scrollLeft = 0;
          scroll.scrollTop = 0;
        } else {
          const newScaledW = Math.round(width * clamped);
          const newOffX = Math.max(pad.left, Math.round(((scroll.clientWidth || 0) - newScaledW) / 2));
          scroll.scrollLeft = Math.max(0, Math.round(docX * clamped + newOffX - localX));
          scroll.scrollTop = Math.max(0, Math.round(docY * clamped + pad.top - localY));
        }
        return;
      }
      redraw();
    };
    // Bind zoom controls (in-place SVG resize + scroll anchor preservation; no teardown flicker)
    $('#zl-lin-zout')?.addEventListener('click', () => { applyZoom(state.zoom - 0.15); });
    $('#zl-lin-zin')?.addEventListener('click', () => { applyZoom(state.zoom + 0.15); });
    $('#zl-lin-zfit')?.addEventListener('click', () => { applyZoom(1); });
    $('#zl-lin-zwhole')?.addEventListener('click', () => {
      const pad = getScrollPadding();
      const padX = pad.left + pad.right + 2;
      const padY = pad.top + pad.bottom + 2;
      const fit = Math.min((scroll.clientWidth - padX) / width, (scroll.clientHeight - padY) / height);
      applyZoom(Math.max(MIN_ZOOM, Math.min(1, +fit.toFixed(2))), undefined, undefined, true);
    });
    scroll?.addEventListener?.('wheel', (ev) => {
      if (!ev.ctrlKey && !ev.metaKey) return;
      ev.preventDefault();
      const factor = Math.max(0.75, Math.min(1.33, Math.exp(-ev.deltaY * 0.0022)));
      applyZoom(state.zoom * factor, ev.clientX, ev.clientY);
    }, { passive: false });
    $('#zl-lin-full')?.addEventListener('click', () => { setFull(!state.full); });
    leaveFull = () => {
      // another view is shown now: only forget full screen
      if (body.isConnected === false) {
        state.full = false;
        removeLinOverlay(false);
        window.ZL_CODE_VIEWER?.syncOverlayLayer?.();
      } else {
        setFull(false);
      }
    };
    function setFull(on) {
      const wasFull = state.full;
      state.full = on;
      state.scrollKey = '';
      if (on && !wasFull) state.pendingFocus = 'overlay-open';
      else if (!on && wasFull) state.pendingFocus = 'overlay-close';
      redraw();
      window.ZL_CODE_VIEWER?.syncOverlayLayer?.();
    }
    const frameDiagram = () => {
      if (!scroll || !scroll.clientWidth) return;
      const availW = scroll.clientWidth - 28;
      const svgEl = scroll.querySelector('svg');
      const focusTop = () => {
        if (!centerPos) return 0;
        const focalY = centerPos.y * state.zoom + 14;
        return focalY > 160 ? Math.max(0, Math.round(focalY - 120)) : 0;
      };
      // Auto-fit diagrams that are moderately wider than the scroll box while keeping text readable;
      // for very wide multi-hop diagrams, stay readable and center on the selected store card.
      if (availW > 0 && width > availW && state.zoom === 1 && !state.userZoomed && svgEl && typeof svgEl.setAttribute === 'function') {
        const fitW = availW / width;
        if (fitW >= AUTO_FIT_MIN) {
          state.zoom = Math.max(AUTO_FIT_MIN, Math.min(1, +fitW.toFixed(2)));
          svgEl.setAttribute('width', String(Math.round(width * state.zoom)));
          svgEl.setAttribute('height', String(Math.round(height * state.zoom)));
          const pctSpan = $('#zl-lin-zfit span');
          if (pctSpan) pctSpan.textContent = `${Math.round(state.zoom * 100)}%`;
          scroll.scrollLeft = 0;
          scroll.scrollTop = focusTop();
          return;
        }
      }
      const scaledW = Math.round(width * state.zoom);
      if (centerPos && availW > 0 && scaledW > availW) {
        const focalX = (centerPos.x + centerPos.w / 2) * state.zoom + 14;
        scroll.scrollLeft = Math.max(0, Math.round(focalX - scroll.clientWidth / 2));
      } else {
        scroll.scrollLeft = 0;
      }
      scroll.scrollTop = focusTop();
    };
    if (keep) [scroll.scrollLeft, scroll.scrollTop] = keep;
    else if (scroll) {
      if (scroll.clientWidth > 0) frameDiagram();
      else if (typeof requestAnimationFrame === 'function') requestAnimationFrame(frameDiagram);
    }
    bindDragPan(scroll);
    if (codeViewerOn && lastLinCodeSync) applyLineageCodeSync(lastLinCodeSync);
    if (state.scrollEdgeDetail) {
      state.scrollEdgeDetail = false;
      if (!state.full) {
        body.querySelector('.zl-lin-edge-detail')?.scrollIntoView?.({ block: 'nearest' });
      }
    }
    if (state.pendingFocus === 'overlay-open') {
      state.pendingFocus = null;
      overlay?.querySelector('#zl-lin-full')?.focus?.();
    } else if (state.pendingFocus === 'overlay-close') {
      state.pendingFocus = null;
      body.querySelector('#zl-lin-full')?.focus?.();
    } else if (state.full && wasInOverlay) {
      let target = null;
      if (activeOverlayId && /^[A-Za-z0-9_-]+$/.test(activeOverlayId)) {
        target = overlay?.querySelector?.(`#${activeOverlayId}`) || null;
      }
      if (!target && activeEdgePair) {
        const escPair = cssEscape(activeEdgePair);
        target = overlay?.querySelector?.(`[data-edge-pair="${escPair}"][tabindex="0"]`)
          || overlay?.querySelector?.(`[data-edge-pair="${escPair}"]`)
          || null;
        if (target && typeof target.getAttribute === 'function' && target.getAttribute('tabindex') === null) {
          target = null;
        }
      }
      if (!target && activeNodeIdx && /^\d+$/.test(activeNodeIdx)) {
        target = overlay?.querySelector?.(`[data-node-idx="${activeNodeIdx}"]`) || null;
      }
      (target || overlay?.querySelector?.('#zl-lin-full'))?.focus?.();
    }
  }

  // ---------- Bidirectional Code -> Lineage SVG Sync ----------
  let lastLinCodeSync = null;
  function applyLineageCodeSync(detail) {
    const svgEl = document.getElementById?.('zl-lin-svg') || document.querySelector?.('.zl-lin-svg');
    if (!svgEl || typeof svgEl.querySelectorAll !== 'function') return;
    svgEl.querySelectorAll('.zl-lin-node.zl-sync-hi, .zl-lin-edge-g.zl-sync-hi').forEach((el) => {
      el.classList?.remove('zl-sync-hi');
    });
    if (!detail || !detail.active) return;
    const norm = (p) => String(p || '').replace(/^f:/, '').replace(/\\/g, '/').replace(/^\.?\//, '').trim();
    const stemOf = (p) => {
      const c = norm(p);
      return c ? c.split('/').pop().replace(/\.[^.]+$/, '').toUpperCase() : '';
    };
    const srcPath = norm(detail.sourcePath);
    const dstPath = norm(detail.targetPath);
    const srcStem = stemOf(srcPath);
    const dstStem = stemOf(dstPath);
    const wantStore = String(detail.storeName || '').trim().toUpperCase();
    const wantTarget = String(detail.target || '').trim().toUpperCase();
    const storeMatches = (name) => {
      const u = String(name || '').trim().toUpperCase();
      if (!u) return false;
      for (const tok of [wantStore, wantTarget]) {
        if (!tok) continue;
        if (u === tok || u.endsWith('.' + tok) || tok.endsWith('.' + u)) return true;
      }
      return false;
    };

    const matchedStoreNames = new Set();
    svgEl.querySelectorAll('.zl-lin-node').forEach((nodeEl) => {
      const stName = nodeEl.dataset?.storeName || '';
      if (storeMatches(stName)) {
        nodeEl.classList?.add('zl-sync-hi');
        matchedStoreNames.add(stName.toUpperCase());
      }
    });

    svgEl.querySelectorAll('.zl-lin-edge-g').forEach((edgeEl) => {
      const pp = norm(edgeEl.dataset?.progPath || '');
      const jp = norm(edgeEl.dataset?.jobPath || '');
      const prog = String(edgeEl.dataset?.prog || '').toUpperCase();
      const job = String(edgeEl.dataset?.job || '').toUpperCase();
      const touched = String(edgeEl.dataset?.stores || '').split('|').filter(Boolean);
      const pathHit = Boolean(
        (srcPath && (pp === srcPath || jp === srcPath))
        || (dstPath && (pp === dstPath || jp === dstPath)),
      );
      const nameHit = Boolean(
        (srcStem && (prog === srcStem || job === srcStem))
        || (dstStem && (prog === dstStem || job === dstStem))
        || (wantTarget && (prog === wantTarget || job === wantTarget)),
      );
      const storeHit = touched.some((s) => matchedStoreNames.has(s.toUpperCase()) || storeMatches(s));
      if (pathHit || nameHit || (storeHit && !srcPath && !dstPath)) {
        edgeEl.classList?.add('zl-sync-hi');
        // Also highlight directly connected store boxes when store name matches
        if (storeHit) {
          for (const s of touched) {
            if (storeMatches(s)) matchedStoreNames.add(s.toUpperCase());
          }
        }
      }
    });
  }

  let linCodeSyncBound = false;
  function ensureLinCodeSyncListener() {
    if (linCodeSyncBound || !hasCodeViewer() || typeof window.addEventListener !== 'function') return;
    linCodeSyncBound = true;
    window.addEventListener('zl-code-sync', (ev) => {
      if (!hasCodeViewer()) return;
      const detail = ev?.detail || null;
      lastLinCodeSync = detail && detail.active ? detail : null;
      applyLineageCodeSync(lastLinCodeSync);
    });
  }
  ensureLinCodeSyncListener();

  Object.assign(L, {
    ROWS_PER_PAGE,
    MAX_PER_COLUMN,
    MAX_CHIPS,
    PREVIEW_CHIPS,
    AUTO_FIT_MIN,
    MIN_ZOOM,
    MAX_ZOOM,
    state,
    selectStore,
    renderLineage,
    renderFocused,
  });

  // the shell calls this on every change of view: any view but this one
  // takes the layer down, without drawing this view again
  window.ZL_DROP_FULL_SCREEN = (nextView) => {
    if (nextView === 'lineage' || !state.full) return;
    state.full = false;
    removeLinOverlay(false);
    window.ZL_CODE_VIEWER?.syncOverlayLayer?.();
  };
  window.ZL_LEAVE_FULL_SCREEN = () => {
    if (!state.full || !leaveFull) return false;
    leaveFull();
    return true;
  };

  // ---------- Registration & cross-view helpers ----------
  window.ZL_EXTRA_VIEWS = Object.assign(window.ZL_EXTRA_VIEWS || {}, { lineage: renderLineage });
  window.ZL_OPEN_LINEAGE = (storeName, storeKind) => {
    state.history = [];
    const idx = findStoreIndexByName(storeName, storeKind);
    if (idx !== null) {
      selectStore(idx, false);
    } else {
      state.selected = null;
      state.selectedPair = null;
      state.kindFilter = 'all';
      state.query = String(storeName || '');
    }
    window.ZL_SHOW_VIEW?.('lineage');
  };
  window.ZL_LINEAGE_SUMMARY = (storeName, storeKind) => {
    const idx = findStoreIndexByName(storeName, storeKind);
    if (idx === null) return null;
    const s = stores[idx];
    return { idx, name: s.name, kind: s.kind, inCount: s.in || 0, outCount: s.out || 0 };
  };

  if (typeof location !== 'undefined' && /(?:^#|[?&])view=lineage(?:&|$)/.test(location.hash || '')) {
    window.ZL_SHOW_VIEW?.('lineage', { force: true, fromHash: true, preserveCode: true });
  }
})();
