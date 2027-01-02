// lucille: Stitch shell router, URL hash sync, sidebar wiring,
// capture-phase keyboard guard, and initial boot.
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;
  const {
    SC, SERVER, files, main, sidebar, openInMap, hasCodeViewer, openCode,
    ensureCodeViewerDocked, openMockOnMap,
    searchBoxHtml, bindSearchBox, pageOf, pagerHtml, bindPager,
  } = S;

  // ---------- View Switching, Sub-Route History & Scroll Restoration ----------
  const VALID_VIEWS = new Set([
    'home', 'metrics', 'domains', 'programs', 'resources', 'lineage',
    'crud', 'impact', 'transaction', 'screens', 'batch', 'status', 'mock', 'map',
  ]);
  const VIEW_TITLES = {
    home: 'Home',
    metrics: 'Metrics',
    domains: 'Domains',
    programs: 'Programs',
    resources: 'Resources',
    lineage: 'Data Lineage',
    crud: 'CRUD Matrix',
    impact: 'Impact',
    transaction: 'Transactions',
    screens: 'Screens',
    batch: 'Batch',
    status: 'Status and Options',
    mock: 'Mock Tests',
    map: 'Full Map',
  };
  let currentView = 'home';
  let hasBooted = false;
  let activeDetail = null; // { view, param } | null
  let skippedListRender = false;
  let lastRenderedView = null;
  let pendingInitialDetail = null;
  let mapFitTimer = null;
  let mapFitRaf = null;
  let viewEnterTimer = null;
  let userToggledMapPanel = false;
  let lastMapStageW = 0;
  let lastMapStageH = 0;
  const viewScrollTop = new Map();

  function cancelMapFit() {
    if (mapFitTimer !== null) {
      clearTimeout(mapFitTimer);
      mapFitTimer = null;
    }
    if (mapFitRaf !== null && typeof cancelAnimationFrame === 'function') {
      cancelAnimationFrame(mapFitRaf);
      mapFitRaf = null;
    }
  }

  function runMapFit(forceFit = false) {
    if (currentView !== 'map') return;
    S.syncMapA11y?.();
    const stageEl = document.getElementById('stage');
    const sw = stageEl?.clientWidth || 0;
    const sh = stageEl?.clientHeight || 0;
    const sizeChanged = Boolean(sw && sh && (sw !== lastMapStageW || sh !== lastMapStageH));
    const hasUserVp = Boolean(!forceFit && window.Floorplan?.hasUserViewport?.());
    if (!hasUserVp || (sizeChanged && !window.Floorplan?.hasUserViewport?.())) {
      try { SC.fit(); } catch { /* ignore */ }
    }
    if (sw && sh) {
      lastMapStageW = sw;
      lastMapStageH = sh;
    }
  }

  function scheduleMapFit(delayMs = 0, opts = {}) {
    cancelMapFit();
    const forceFit = Boolean(opts && opts.forceFit);
    if (delayMs > 0) {
      mapFitTimer = setTimeout(() => {
        mapFitTimer = null;
        runMapFit(forceFit);
      }, delayMs);
    } else if (typeof requestAnimationFrame === 'function') {
      mapFitRaf = requestAnimationFrame(() => {
        mapFitRaf = null;
        runMapFit(forceFit);
      });
    } else {
      runMapFit(forceFit);
    }
  }

  function triggerViewEnter(kind = 'view') {
    if (!main || S.prefersReducedMotion?.()) return;
    const target = main.firstElementChild || main;
    if (!target || !target.classList) return;
    const cls = kind === 'detail' ? 'zl-detail-enter' : kind === 'back' ? 'zl-back-enter' : 'zl-view-enter';
    clearTimeout(viewEnterTimer);
    target.classList.remove('zl-view-enter', 'zl-detail-enter', 'zl-back-enter');
    void target.offsetWidth;
    target.classList.add(cls);
    const cleanup = () => {
      clearTimeout(viewEnterTimer);
      target.classList?.remove(cls);
    };
    target.addEventListener?.('animationend', cleanup, { once: true });
    viewEnterTimer = setTimeout(cleanup, 240);
  }

  function focusMainAfterNav(opts = {}) {
    if (!main || opts.skipFocus) return;
    const active = document.activeElement;
    const keepFocus = active && main.contains(active) && active !== main;
    if (keepFocus) return;
    if (typeof main.focus === 'function') {
      try { main.focus({ preventScroll: true }); } catch { /* ignore */ }
    }
  }

  function parseViewHash(rawHash = location.hash) {
    const raw = String(rawHash || '').replace(/^#/, '');
    if (!raw) return null;
    try {
      const params = new URLSearchParams(raw);
      const v = (params.get('view') || '').trim().toLowerCase();
      return VALID_VIEWS.has(v) ? v : null;
    } catch {
      const m = raw.match(/(?:^|&)view=([a-z]+)(?:&|$)/i);
      const v = m ? m[1].toLowerCase() : '';
      return VALID_VIEWS.has(v) ? v : null;
    }
  }

  function parseDetailHash(rawHash = location.hash) {
    const raw = String(rawHash || '').replace(/^#/, '');
    if (!raw) return null;
    try {
      const params = new URLSearchParams(raw);
      const d = params.get('detail');
      return d && d.trim() ? d : null;
    } catch {
      const m = raw.match(/(?:^|&)detail=([^&]+)/i);
      if (!m) return null;
      try { return decodeURIComponent(m[1]); } catch { return m[1]; }
    }
  }

  function encodeHashParamVal(val) {
    return encodeURIComponent(String(val)).replace(/%2F/gi, '/');
  }

  function hasCodeHashParam(rawHash = location.hash) {
    if (window.FLOORPLAN_FEATURES && window.FLOORPLAN_FEATURES.codeViewer === false) {
      return false;
    }
    const raw = String(rawHash || '').replace(/^#/, '');
    if (!raw) return false;
    try {
      const code = new URLSearchParams(raw).get('code');
      return Boolean(code && code.trim());
    } catch {
      return /(?:^|&)code=[^&]+/.test(raw);
    }
  }

  function buildViewHash(view, preserveCode = false, detailParam = null) {
    const parts = [`view=${encodeURIComponent(view)}`];
    if (detailParam) {
      parts.push(`detail=${encodeHashParamVal(detailParam)}`);
    }
    const allowCode = !window.FLOORPLAN_FEATURES || window.FLOORPLAN_FEATURES.codeViewer !== false;
    if (allowCode && (preserveCode || !hasBooted || (hasCodeViewer() && window.ZL_CODE_VIEWER?.isOpen?.()))) {
      try {
        const cur = new URLSearchParams(String(location.hash || '').replace(/^#/, ''));
        const code = cur.get('code');
        if (code) {
          parts.push(`code=${encodeHashParamVal(code)}`);
          const line = cur.get('line');
          if (line) parts.push(`line=${encodeURIComponent(line)}`);
          const end = cur.get('end');
          if (end) parts.push(`end=${encodeURIComponent(end)}`);
          const symbol = cur.get('symbol');
          if (symbol) parts.push(`symbol=${encodeURIComponent(symbol)}`);
        }
      } catch { /* ignore */ }
    }
    return '#' + parts.join('&');
  }

  function hashesEquivalent(a, b) {
    if (a === b) return true;
    try {
      const pa = new URLSearchParams(String(a || '').replace(/^#/, ''));
      const pb = new URLSearchParams(String(b || '').replace(/^#/, ''));
      const keys = new Set([...pa.keys(), ...pb.keys()]);
      for (const k of keys) {
        if (pa.get(k) !== pb.get(k)) return false;
      }
      return true;
    } catch {
      return false;
    }
  }

  function syncNavChrome(view) {
    const isMap = view === 'map';
    const homeBtn = document.getElementById('zl-home-btn');
    if (homeBtn) {
      homeBtn.classList.toggle('active', view === 'home');
      if (view === 'home') homeBtn.setAttribute('aria-current', 'page');
      else homeBtn.removeAttribute('aria-current');
    }
    sidebar?.querySelectorAll('.zl-nav-item').forEach((b) => {
      const active = b.dataset.view === view;
      b.classList.toggle('active', active);
      if (active) b.setAttribute('aria-current', 'page');
      else b.removeAttribute('aria-current');
    });
    const mapBtn = document.getElementById('zl-map-btn');
    if (mapBtn) {
      mapBtn.classList.toggle('active', isMap);
      if (isMap) mapBtn.setAttribute('aria-current', 'page');
      else mapBtn.removeAttribute('aria-current');
    }
    S.syncSidebarActive?.(view);
  }

  function renderViewContent(view) {
    skippedListRender = false;
    S.unbindListKeyNav?.(main);
    S.stopBmsRo?.();
    if (S.views[view]) {
      lastRenderedView = view;
      S.views[view]();
    } else if (window.ZL_EXTRA_VIEWS?.[view]) {
      lastRenderedView = view;
      window.ZL_EXTRA_VIEWS[view](main, {
        setView,
        openInMap,
        openCode,
        searchBoxHtml,
        bindSearchBox,
        pageOf,
        pagerHtml,
        bindPager,
      });
    } else {
      lastRenderedView = null;
    }
  }

  function saveListScroll(view) {
    if (hasBooted && view !== 'map' && main && !activeDetail && !skippedListRender) {
      viewScrollTop.set(view, main.scrollTop);
    }
  }

  function scrollMainToTop() {
    if (!main) return;
    if (typeof main.scrollTo === 'function') {
      try {
        main.scrollTo({ top: 0, behavior: S.prefersReducedMotion?.() ? 'auto' : 'smooth' });
        return;
      } catch { /* fall back */ }
    }
    main.scrollTop = 0;
  }

  function handleSameViewClick(view, opts) {
    if (!hasBooted || view === 'map' || view !== currentView || activeDetail || opts.force || opts.fromHash || opts.skipRender) {
      return false;
    }
    if (lastRenderedView !== view || Boolean(main?.querySelector?.('.zl-back-btn'))) {
      return false;
    }
    S.closeMobileDrawer?.(false);
    scrollMainToTop();
    return true;
  }

  function setView(view, opts = {}) {
    if (!VALID_VIEWS.has(view)) view = 'home';
    if (handleSameViewClick(view, opts)) return;
    const prevView = currentView;
    const isMap = view === 'map';
    saveListScroll(prevView);
    S.unbindListKeyNav?.(main);
    S.stopBmsRo?.();
    currentView = view;
    activeDetail = null;
    cancelMapFit();
    if (prevView === 'home' && view !== 'home') S.cancelHomeAsk?.();
    window.ZL_DROP_FULL_SCREEN?.(view);
    S.closeEngineMenu?.(false);
    S.closeMobileDrawer?.(false);
    document.body.classList.toggle('zl-shell-active', !isMap);
    if (main) main.hidden = isMap;

    syncNavChrome(view);

    if (!opts.fromHash && !opts.skipPush) {
      const hasDeepMapHash = /[#&](v|s|c|f)=/.test(location.hash);
      if (!isMap || !hasDeepMapHash) {
        const targetHash = buildViewHash(view, Boolean(opts.preserveCode));
        if (!hashesEquivalent(location.hash, targetHash)) {
          const st = { zlView: view, zlDetail: null };
          try {
            if (opts.replace) history.replaceState(st, '', targetHash);
            else history.pushState(st, '', targetHash);
          } catch { location.hash = targetHash; }
        }
      }
    }

    if (isMap) {
      skippedListRender = false;
      lastRenderedView = null;
      if (window.matchMedia('(max-width: 960px)').matches && !userToggledMapPanel) {
        document.body.classList.add('no-panel');
        document.getElementById('btn-panel')?.setAttribute('aria-expanded', 'false');
      }
      S.syncMapA11y?.();
      if (!opts.skipFit) scheduleMapFit(0, { forceFit: Boolean(opts.forceFit) });
      if (hasBooted) S.announceRoute?.(VIEW_TITLES.map);
      return;
    }

    if (opts.skipRender) {
      skippedListRender = true;
      lastRenderedView = null;
      if (main) main.scrollTop = 0;
      return;
    }

    renderViewContent(view);
    if (main) {
      const savedScroll = opts.resetScroll ? 0 : (viewScrollTop.get(view) || 0);
      main.scrollTop = savedScroll;
    }
    if (hasBooted) {
      triggerViewEnter(opts.transition || 'view');
      S.announceRoute?.(VIEW_TITLES[view] || view);
      focusMainAfterNav(opts);
    }
  }

  function setDetailRoute(view, detailParam, opts = {}) {
    const targetView = VALID_VIEWS.has(view) ? view : currentView;
    const paramStr = detailParam != null ? String(detailParam) : '';
    if (currentView === targetView) saveListScroll(targetView);
    S.unbindListKeyNav?.(main);
    if (targetView !== 'screens') S.stopBmsRo?.();
    if (currentView !== targetView) {
      saveListScroll(currentView);
      if (currentView === 'home' && targetView !== 'home') S.cancelHomeAsk?.();
      window.ZL_DROP_FULL_SCREEN?.(targetView);
      currentView = targetView;
      document.body.classList.toggle('zl-shell-active', targetView !== 'map');
      if (main) main.hidden = targetView === 'map';
      syncNavChrome(targetView);
    }
    skippedListRender = false;
    lastRenderedView = null;
    S.closeEngineMenu?.(false);
    S.closeMobileDrawer?.(false);
    activeDetail = paramStr
      ? { view: targetView, param: paramStr, onBack: typeof opts.onBack === 'function' ? opts.onBack : null }
      : null;

    if (!opts.fromHash && !opts.skipPush && paramStr) {
      const targetHash = buildViewHash(targetView, Boolean(opts.preserveCode), paramStr);
      if (!hashesEquivalent(location.hash, targetHash)) {
        const st = { zlView: targetView, zlDetail: paramStr };
        try {
          if (opts.replace) history.replaceState(st, '', targetHash);
          else history.pushState(st, '', targetHash);
        } catch { location.hash = targetHash; }
      }
    }

    if (main) main.scrollTop = 0;
    if (hasBooted) {
      const baseTitle = VIEW_TITLES[targetView] || targetView;
      S.announceRoute?.(opts.label ? `${baseTitle}: ${opts.label}` : `${baseTitle} details`);
      const snapView = targetView;
      const snapParam = paramStr;
      const finishDetailNav = () => {
        if (snapParam && (!activeDetail || activeDetail.view !== snapView || activeDetail.param !== snapParam)) return;
        triggerViewEnter('detail');
        focusMainAfterNav(opts);
      };
      if (typeof Promise === 'function') Promise.resolve().then(finishDetailNav);
      else finishDetailNav();
    }
    if (opts.label && typeof opts.run === 'function') {
      S.recordRecent?.({
        key: opts.key || `detail:${targetView}:${paramStr}`,
        kind: opts.kind || (VIEW_TITLES[targetView] || targetView),
        label: opts.label,
        sub: opts.sub || '',
        view: opts.view || targetView,
        detail: opts.detail != null ? String(opts.detail) : paramStr,
        codePath: opts.codePath || '',
        codeLine: opts.codeLine || 1,
        run: opts.run,
      });
    }
  }

  function clearDetailRoute(view, opts = {}) {
    const targetView = VALID_VIEWS.has(view) ? view : currentView;
    if (
      opts.useHistoryBack
      && history.state
      && history.state.zlDetail
      && history.state.zlView === targetView
    ) {
      try {
        history.back();
        return true;
      } catch { /* fall through to direct restore */ }
    }
    const prevDetail = activeDetail;
    const wasDetail = Boolean(prevDetail);
    activeDetail = null;
    S.unbindListKeyNav?.(main);
    S.stopBmsRo?.();
    if (opts.useHistoryBack && typeof prevDetail?.onBack === 'function') {
      prevDetail.onBack();
      return true;
    }
    if (!opts.fromHash && !opts.skipPush) {
      const targetHash = buildViewHash(targetView, Boolean(opts.preserveCode), null);
      if (!hashesEquivalent(location.hash, targetHash)) {
        const st = { zlView: targetView, zlDetail: null };
        try {
          if (opts.replace) history.replaceState(st, '', targetHash);
          else history.pushState(st, '', targetHash);
        } catch { location.hash = targetHash; }
      }
    }
    if (currentView !== targetView) {
      currentView = targetView;
      document.body.classList.toggle('zl-shell-active', targetView !== 'map');
      if (main) main.hidden = targetView === 'map';
      syncNavChrome(targetView);
    }
    if (!opts.skipRender && targetView !== 'map') {
      renderViewContent(targetView);
      if (main) {
        main.scrollTop = opts.resetScroll ? 0 : (viewScrollTop.get(targetView) || 0);
      }
      if (hasBooted) {
        triggerViewEnter(wasDetail ? 'back' : 'view');
        S.announceRoute?.(VIEW_TITLES[targetView] || targetView);
        focusMainAfterNav(opts);
      }
    }
    return true;
  }

  S._onDetailHandlerRegistered = (view, fn) => {
    if (pendingInitialDetail && pendingInitialDetail.view === view) {
      const { param } = pendingInitialDetail;
      pendingInitialDetail = null;
      if (currentView === view) {
        const handled = Boolean(fn(param, { fromHash: true, skipPush: true }));
        if (!handled) {
          const cleanHash = buildViewHash(view, hasCodeHashParam(location.hash), null);
          if (!hashesEquivalent(location.hash, cleanHash)) {
            try {
              history.replaceState({ zlView: view, zlDetail: null }, '', cleanHash);
            } catch { /* ignore */ }
          }
          renderViewContent(view);
        }
      }
    }
  };

  S.setView = setView;
  S.setDetailRoute = setDetailRoute;
  S.clearDetailRoute = clearDetailRoute;
  S.getActiveDetail = () => (activeDetail ? { view: activeDetail.view, param: activeDetail.param } : null);
  S.triggerViewEnter = triggerViewEnter;
  S.getCurrentView = () => currentView;
  S.scheduleMapFit = scheduleMapFit;
  window.ZL_SHOW_VIEW = (view, opts) => setView(view, opts);

  // ---------- Code Viewer -> Ask & Mock Workflow Bridges ----------
  function formatCodeSelectionPrompt(payload, isMultiline) {
    if (typeof window.ZL_FORMAT_CODE_PROMPT === 'function') {
      return window.ZL_FORMAT_CODE_PROMPT(payload, isMultiline);
    }
    const p = payload && typeof payload === 'object' ? payload : {};
    const path = String(p.path || '').replace(/^f:/, '').trim();
    const name = String(p.name || path.split('/').pop() || 'code selection').trim();
    const startLine = Math.max(0, Math.floor(Number(p.startLine) || 0));
    const rawEnd = Math.floor(Number(p.endLine) || 0);
    const endLine = rawEnd >= startLine ? rawEnd : startLine;
    const paragraph = String(p.paragraph || '').trim();
    const rawSnippet = String(p.snippet || '').replace(/\r\n?/g, '\n').trim();
    const loc = path || name;
    const lineRef = startLine > 0
      ? (endLine > startLine ? ` L${startLine}-L${endLine}` : ` L${startLine}`)
      : '';
    const paraRef = paragraph ? ` (${paragraph})` : '';
    const head = `Explain ${loc}${lineRef}${paraRef}`;
    if (!rawSnippet) return `${head}?`;
    const clipped = rawSnippet.slice(0, 1200);
    if (isMultiline) return `${head}:\n\`\`\`\n${clipped}\n\`\`\``;
    const flat = clipped.replace(/\s*\n+\s*/g, ' ').replace(/\s{2,}/g, ' ').trim();
    return flat ? `${head}: ${flat}` : `${head}?`;
  }

  window.ZL_ASK_CODE_SELECTION = (payload) => {
    const p = payload && typeof payload === 'object' ? payload : {};
    const path = String(p.path || '').replace(/^f:/, '').trim();
    const label = String(p.name || path.split('/').pop() || 'selection').trim();
    ensureCodeViewerDocked();
    if (document.body.classList.contains('zl-shell-active')) {
      if (currentView !== 'home') setView('home');
      const input = document.getElementById('zl-home-ask-input');
      if (input) {
        const prompt = formatCodeSelectionPrompt(p, input.tagName === 'TEXTAREA');
        input.value = prompt;
        input.dispatchEvent(new Event('input', { bubbles: true }));
        try {
          input.focus();
          if (typeof input.setSelectionRange === 'function') {
            input.setSelectionRange(prompt.length, prompt.length);
          }
          input.scrollIntoView?.({ block: 'center', behavior: S.prefersReducedMotion?.() ? 'auto' : 'smooth' });
        } catch { /* ignore */ }
        const canAskNow = !!(SERVER && SERVER.token && !SC.exported);
        SC.toast?.(canAskNow
          ? `Prompt pre-filled for ${label} — press Enter to ask`
          : `Prompt pre-filled for ${label} (run lu floorplan serve for live Ask)`);
        return true;
      }
    }
    if (typeof window.ZL_ASK_MAP_SELECTION === 'function') {
      return window.ZL_ASK_MAP_SELECTION(p);
    }
    const askWrap = document.getElementById('ask');
    if (askWrap) askWrap.hidden = false;
    const mapInput = document.getElementById('ask-input') || document.getElementById('ask-q');
    if (!mapInput) return false;
    const prompt = formatCodeSelectionPrompt(p, mapInput.tagName === 'TEXTAREA');
    mapInput.value = prompt;
    mapInput.dispatchEvent(new Event('input', { bubbles: true }));
    if (!mapInput.disabled) {
      try {
        mapInput.focus();
        if (typeof mapInput.setSelectionRange === 'function') {
          mapInput.setSelectionRange(prompt.length, prompt.length);
        }
      } catch { /* ignore */ }
    }
    SC.toast?.(`Prompt pre-filled for ${label} — press Enter to ask`);
    return true;
  };

  window.ZL_OPEN_MOCK_FOR_PROGRAM = (path, opts = {}) => {
    const clean = String(path || '').replace(/^f:/, '').trim();
    if (!clean) return false;
    const o = opts && typeof opts === 'object' ? opts : {};
    const fileRec = files.find((f) => f.p === clean);
    const ctx = {
      path: clean,
      name: String(o.name || fileRec?.name || clean.split('/').pop() || clean).trim(),
      line: Math.max(0, Math.floor(Number(o.line) || 0)),
      target: String(o.target || '').trim(),
      boundary: String(o.boundary || '').trim(),
    };
    window._zlMockTarget = ctx;
    if (document.body.classList.contains('zl-shell-active')) {
      ensureCodeViewerDocked();
      setView('mock');
      return true;
    }
    return openMockOnMap(clean, ctx);
  };

  // Every entry the shell writes carries view=<name> (plus optional detail & code/line/end);
  // map entries carry v/s/c/f or an empty fragment.
  const followHistory = () => {
    const rawHash = String(location.hash || '').replace(/^#/, '');
    const viewFromHash = parseViewHash(location.hash);
    const detailFromHash = parseDetailHash(location.hash);
    if (viewFromHash) {
      const stripInvalidDetailHash = () => {
        const cleanHash = buildViewHash(viewFromHash, hasCodeHashParam(location.hash), null);
        if (!hashesEquivalent(location.hash, cleanHash)) {
          try {
            history.replaceState({ zlView: viewFromHash, zlDetail: null }, '', cleanHash);
          } catch { /* ignore */ }
        }
      };
      if (viewFromHash === currentView) {
        if (detailFromHash) {
          if (!activeDetail || activeDetail.view !== viewFromHash || activeDetail.param !== detailFromHash) {
            const handler = S.detailHandlers?.[viewFromHash];
            const handled = typeof handler === 'function'
              ? Boolean(handler(detailFromHash, { fromHash: true, skipPush: true }))
              : false;
            if (!handled) {
              stripInvalidDetailHash();
              clearDetailRoute(viewFromHash, { fromHash: true, skipPush: true });
            }
          }
        } else if (activeDetail) {
          clearDetailRoute(viewFromHash, { fromHash: true, skipPush: true });
        }
        return;
      }
      if (detailFromHash && typeof S.detailHandlers?.[viewFromHash] === 'function') {
        setView(viewFromHash, { fromHash: true, skipRender: true });
        const handled = Boolean(S.detailHandlers[viewFromHash](detailFromHash, { fromHash: true, skipPush: true }));
        if (!handled) {
          stripInvalidDetailHash();
          renderViewContent(viewFromHash);
          if (main) main.scrollTop = viewScrollTop.get(viewFromHash) || 0;
        }
      } else {
        setView(viewFromHash, { fromHash: true });
      }
      return;
    }
    const hasMapParam = /(?:^|&)(v|s|c|f)=/.test(rawHash);
    const hasCodeParam = hasCodeHashParam(location.hash);
    if (hasCodeParam && !hasMapParam) return;
    if (currentView !== 'map') setView('map', { fromHash: true });
  };
  window.addEventListener('hashchange', followHistory);
  window.addEventListener('popstate', followHistory);

  // Wire sidebar navigation & footer actions
  document.getElementById('zl-home-btn')?.addEventListener('click', () => setView('home'));
  document.getElementById('zl-map-btn')?.addEventListener('click', () => setView('map'));
  document.getElementById('zl-export-btn')?.addEventListener('click', () => {
    S.closeMobileDrawer?.(false);
    document.getElementById('btn-export')?.click();
  });
  sidebar?.querySelectorAll('.zl-nav-item').forEach((b) => {
    b.addEventListener('click', () => setView(b.dataset.view));
  });
  document.getElementById('btn-panel')?.addEventListener('click', () => { userToggledMapPanel = true; });

  // Capture-phase keyboard guard: handle Stitch shortcuts & prevent map hotkeys
  // from leaking when zl-shell-active
  window.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && S.engineMenu && !S.engineMenu.hidden) {
      e.preventDefault();
      e.stopImmediatePropagation();
      S.closeEngineMenu?.(true);
      return;
    }
    // Ctrl/Cmd+K opens/closes the shell's palette from every view, the map included
    if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      e.stopImmediatePropagation();
      if (S.cmdPal?.hidden) {
        if (S.isShortcutsModalOpen?.()) S.closeShortcutsModal?.(false);
        if (hasCodeViewer() && window.ZL_CODE_SEARCH?.isOpen?.()) window.ZL_CODE_SEARCH.close?.(false);
        S.openCmdPalette?.();
      } else S.closeCmdPalette?.(true);
      return;
    }
    if (S.isShortcutsModalOpen?.()) {
      if (e.key === 'Escape' || e.key === '?') {
        e.preventDefault();
        e.stopImmediatePropagation();
        S.closeShortcutsModal?.(true);
        return;
      }
      if (e.key === 'Tab' && S.shortcutsModal) {
        const focusables = [...S.shortcutsModal.querySelectorAll('button:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])')]
          .filter((el) => !el.hidden && el.offsetParent !== null);
        if (focusables.length) {
          const first = focusables[0];
          const last = focusables[focusables.length - 1];
          if (e.shiftKey && (document.activeElement === first || !S.shortcutsModal.contains(document.activeElement))) {
            e.preventDefault();
            e.stopImmediatePropagation();
            last.focus();
            return;
          }
          if (!e.shiftKey && (document.activeElement === last || !S.shortcutsModal.contains(document.activeElement))) {
            e.preventDefault();
            e.stopImmediatePropagation();
            first.focus();
            return;
          }
        }
        return;
      }
      if (e.key !== 'Enter' && e.key !== ' ') {
        e.stopImmediatePropagation();
        e.stopPropagation();
      }
      return;
    }
    if (S.cmdPal && !S.cmdPal.hidden) {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopImmediatePropagation();
        S.closeCmdPalette?.(true);
        return;
      }
      if (e.key === 'Tab') {
        const focusables = [...S.cmdPal.querySelectorAll('input:not([disabled]), button:not([disabled]), [tabindex]:not([tabindex="-1"])')]
          .filter((el) => el.offsetParent !== null);
        if (focusables.length) {
          const first = focusables[0];
          const last = focusables[focusables.length - 1];
          if (e.shiftKey && (document.activeElement === first || !S.cmdPal.contains(document.activeElement))) {
            e.preventDefault();
            e.stopImmediatePropagation();
            last.focus();
            return;
          }
          if (!e.shiftKey && (document.activeElement === last || !S.cmdPal.contains(document.activeElement))) {
            e.preventDefault();
            e.stopImmediatePropagation();
            first.focus();
            return;
          }
        }
        return;
      }
      if (document.activeElement !== S.cmdInput && e.key !== 'Enter' && e.key !== ' ') {
        e.stopImmediatePropagation();
        e.stopPropagation();
      }
      return;
    }
    if (hasCodeViewer()) {
      // Global code search modal gets priority over the code viewer (Esc closes search
      // before viewer, and Ctrl/Cmd+Shift+F works globally from any view including Map)
      if (window.ZL_CODE_SEARCH && window.ZL_CODE_SEARCH.handleKeydown && window.ZL_CODE_SEARCH.handleKeydown(e)) {
        return;
      }
    }
    // Sequence view and COBOL Intelligence modals handle Escape whenever enabled or open
    if ((hasCodeViewer() || window.ZL_SEQUENCE_VIEW?.isOpen?.()) && window.ZL_SEQUENCE_VIEW?.handleKeydown?.(e)) {
      return;
    }
    if ((hasCodeViewer() || window.ZL_COBOL_INTEL?.isOpen?.()) && window.ZL_COBOL_INTEL?.handleKeydown?.(e)) {
      return;
    }
    if (hasCodeViewer()) {
      // Integrated code viewer gets priority for Esc, Ctrl/Cmd+F, Ctrl/Cmd+G,
      // viewer history, and input protection before lineage fullscreen or shell/map hotkeys
      if (window.ZL_CODE_VIEWER && window.ZL_CODE_VIEWER.handleKeydown && window.ZL_CODE_VIEWER.handleKeydown(e)) {
        return;
      }
    }
    // Esc leaves a view's full-screen layer (the lineage diagram) before
    // anything else; the guard below would stop it reaching the view
    if (e.key === 'Escape' && window.ZL_LEAVE_FULL_SCREEN?.()) {
      e.preventDefault();
      e.stopImmediatePropagation();
      return;
    }
    // Let viewer.html's #modal handle Escape (and avoid stealing focus with '/')
    if (document.getElementById('modal')?.classList.contains('open')) return;
    if (e.key === 'Escape' && S.closeMobileDrawer?.(true)) {
      e.preventDefault();
      e.stopImmediatePropagation();
      return;
    }
    const specModalOpen = document.getElementById('zl-spec-modal')?.hidden === false;
    const fieldImpactOpen = document.getElementById('zl-field-impact-modal')?.hidden === false;
    const archOverlayOpen = Boolean(document.documentElement?.classList?.contains('zl-arch-on'));
    const anyForegroundOverlayOpen = Boolean(
      archOverlayOpen
      || specModalOpen
      || fieldImpactOpen
      || window.ZL_SEQUENCE_VIEW?.isOpen?.()
      || window.ZL_COBOL_INTEL?.isOpen?.()
      || (hasCodeViewer() && (
        window.ZL_CODE_SEARCH?.isOpen?.()
        || window.ZL_CODE_VIEWER?.isOpen?.()
      )),
    );
    const activeTag = document.activeElement?.tagName || '';
    const inEditableField = /INPUT|TEXTAREA|SELECT/.test(activeTag) || Boolean(document.activeElement?.isContentEditable);
    if (
      e.key === '?'
      && !e.ctrlKey
      && !e.metaKey
      && !e.altKey
      && !e.isComposing
      && e.keyCode !== 229
      && !inEditableField
      && (!S.engineMenu || S.engineMenu.hidden)
      && !S.isMobileDrawerOpen?.()
      && !document.getElementById('palette')?.classList?.contains('open')
      && !anyForegroundOverlayOpen
    ) {
      e.preventDefault();
      e.stopImmediatePropagation();
      S.openShortcutsModal?.();
      return;
    }
    if (!document.body.classList.contains('zl-shell-active')) return;
    if (specModalOpen || fieldImpactOpen) return;
    const tag = activeTag;
    const inField = inEditableField;
    const input = main?.querySelector('.zl-search-input, #zl-lin-input, #zl-home-ask-input');

    if (e.key === '/' && !inField && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault();
      e.stopImmediatePropagation();
      if (input) input.focus();
      return;
    }
    if (e.key === 'Escape' && inField && input && document.activeElement === input) {
      e.preventDefault();
      e.stopImmediatePropagation();
      input.value = '';
      input.dispatchEvent(new Event('input'));
      input.blur();
      return;
    }
    // Step back from an active detail sub-view via Escape or Alt+ArrowLeft
    if (
      !inField
      && !anyForegroundOverlayOpen
      && activeDetail
      && ((e.key === 'Escape' && !e.ctrlKey && !e.metaKey && !e.altKey)
        || (e.altKey && !e.ctrlKey && !e.metaKey && e.key === 'ArrowLeft'))
    ) {
      e.preventDefault();
      e.stopImmediatePropagation();
      clearDetailRoute(activeDetail.view, { useHistoryBack: true });
      return;
    }
    if (!inField) {
      const isMapHotkey = e.key === 'Escape'
        || e.key === 'Backspace'
        || e.key === '+'
        || e.key === '-'
        || e.key === '='
        || e.key === '0'
        || e.key === 'ArrowLeft'
        || e.key === 'ArrowRight'
        || (!e.ctrlKey && !e.metaKey && !e.altKey && /^[a-zA-Z]$/.test(e.key));
      if (isMapHotkey) {
        e.stopImmediatePropagation();
        e.stopPropagation();
      }
    }
  }, true);

  // Open deep links or #view=... hash; otherwise start on the Stitch Starting Page
  const initialHashView = parseViewHash();
  const initialHashDetail = initialHashView ? parseDetailHash() : null;
  const hasMapHash = /[#&](v|s|c|f)=/.test(location.hash);
  const hasCodeHash = hasCodeHashParam(location.hash);
  const initialView = initialHashView || (hasMapHash ? 'map' : 'home');
  const initialDetailHandler = initialHashDetail ? S.detailHandlers?.[initialView] : null;
  // the first entry is replaced, not pushed: Back must not reach an entry
  // with no fragment, which reads as the map's root
  setView(initialView, {
    fromHash: !!initialHashView || hasMapHash,
    preserveCode: hasCodeHash,
    replace: true,
    skipFit: hasMapHash,
    skipRender: Boolean(initialHashDetail && typeof initialDetailHandler === 'function'),
  });
  if (initialHashDetail) {
    if (typeof initialDetailHandler === 'function') {
      const handled = Boolean(initialDetailHandler(initialHashDetail, { fromHash: true, skipPush: true }));
      if (!handled) {
        const cleanHash = buildViewHash(initialView, hasCodeHash, null);
        if (!hashesEquivalent(location.hash, cleanHash)) {
          try {
            history.replaceState({ zlView: initialView, zlDetail: null }, '', cleanHash);
          } catch { /* ignore */ }
        }
        renderViewContent(initialView);
      }
    } else {
      pendingInitialDetail = { view: initialView, param: initialHashDetail };
    }
  }
  hasBooted = true;
  if (hasCodeHash) {
    const syncInitialCode = () => {
      if (window.ZL_CODE_VIEWER && !window.ZL_CODE_VIEWER.isOpen?.()) {
        window.ZL_CODE_VIEWER.syncFromHash?.();
      }
    };
    if (typeof Promise === 'function') Promise.resolve().then(syncInitialCode);
    else syncInitialCode();
  }
})();
