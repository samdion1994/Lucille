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

  // ---------- View Switching & URL Hash Sync ----------
  const VALID_VIEWS = new Set([
    'home', 'metrics', 'domains', 'programs', 'resources', 'lineage',
    'crud', 'impact', 'connections', 'transaction', 'screens', 'batch', 'status', 'mock', 'map',
  ]);
  let currentView = 'home';
  let mapFitTimer = null;
  let userToggledMapPanel = false;

  function scheduleMapFit() {
    clearTimeout(mapFitTimer);
    mapFitTimer = setTimeout(() => {
      mapFitTimer = null;
      if (currentView !== 'map') return;
      S.syncMapA11y?.();
      try { SC.fit(); } catch { /* ignore */ }
    }, 220);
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

  function encodeHashParamVal(val) {
    return encodeURIComponent(String(val)).replace(/%2F/gi, '/');
  }

  function buildViewHash(view, preserveCode = false) {
    const parts = [`view=${encodeURIComponent(view)}`];
    if (hasCodeViewer() && (preserveCode || window.ZL_CODE_VIEWER?.isOpen?.())) {
      try {
        const cur = new URLSearchParams(String(location.hash || '').replace(/^#/, ''));
        const code = cur.get('code');
        if (code) {
          parts.push(`code=${encodeHashParamVal(code)}`);
          const line = cur.get('line');
          if (line) parts.push(`line=${encodeURIComponent(line)}`);
          const end = cur.get('end');
          if (end) parts.push(`end=${encodeURIComponent(end)}`);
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

  function setView(view, opts = {}) {
    if (!VALID_VIEWS.has(view)) view = 'home';
    const prevView = currentView;
    currentView = view;
    clearTimeout(mapFitTimer);
    mapFitTimer = null;
    if (prevView === 'home' && view !== 'home') S.cancelHomeAsk?.();
    S.closeEngineMenu?.(false);
    S.closeHelpPopover?.(false);
    // a view's full-screen layer sits over the page: the view being left
    // takes it down (a link, the sidebar, Back or Forward)
    window.ZL_DROP_FULL_SCREEN?.(view);
    const isMap = view === 'map';
    document.body.classList.toggle('zl-shell-active', !isMap);
    if (S.topbar) S.topbar.hidden = isMap;
    S.syncTopbarView?.(view);
    if (main) {
      main.hidden = isMap;
      if (!isMap) main.scrollTop = 0;
    }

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

    if (!opts.fromHash && !opts.skipPush) {
      const hasDeepMapHash = /[#&](v|s|c|f)=/.test(location.hash);
      if (!isMap || !hasDeepMapHash) {
        const targetHash = buildViewHash(view, Boolean(opts.preserveCode));
        if (!hashesEquivalent(location.hash, targetHash)) {
          try {
            if (opts.replace) history.replaceState(null, '', targetHash);
            else history.pushState(null, '', targetHash);
          } catch { location.hash = targetHash; }
        }
      }
    }

    if (isMap) {
      if (window.matchMedia('(max-width: 960px)').matches && !userToggledMapPanel) {
        document.body.classList.add('no-panel');
        document.getElementById('btn-panel')?.setAttribute('aria-expanded', 'false');
      }
      S.syncMapA11y?.();
      if (!opts.skipFit) scheduleMapFit();
      return;
    }

    if (S.views[view]) {
      S.views[view]();
    } else if (window.ZL_EXTRA_VIEWS?.[view]) {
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
    }
  }

  S.setView = setView;
  S.getCurrentView = () => currentView;
  S.scheduleMapFit = scheduleMapFit;
  window.ZL_SHOW_VIEW = (view) => setView(view);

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
          input.scrollIntoView?.({ block: 'center', behavior: 'smooth' });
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

  // Every entry the shell writes carries view=<name> (plus optional code/line/end);
  // map entries carry v/s/c/f or an empty fragment.
  const followHistory = () => {
    const rawHash = String(location.hash || '').replace(/^#/, '');
    const viewFromHash = parseViewHash(location.hash);
    if (viewFromHash) {
      if (viewFromHash !== currentView) setView(viewFromHash, { fromHash: true });
      return;
    }
    const hasMapParam = /(?:^|&)(v|s|c|f)=/.test(rawHash);
    const hasCodeParam = hasCodeViewer() && /(?:^|&)code=/.test(rawHash);
    if (hasCodeParam && !hasMapParam) return;
    if (currentView !== 'map') setView('map', { fromHash: true });
  };
  window.addEventListener('hashchange', followHistory);
  window.addEventListener('popstate', followHistory);

  // Wire sidebar navigation & footer actions
  document.getElementById('zl-home-btn')?.addEventListener('click', () => setView('home'));
  document.getElementById('zl-map-btn')?.addEventListener('click', () => setView('map'));
  document.getElementById('zl-export-btn')?.addEventListener('click', () => {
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
    if (e.key === 'Escape' && S.helpPopover && !S.helpPopover.hidden) {
      e.preventDefault();
      e.stopImmediatePropagation();
      S.closeHelpPopover?.(true);
      return;
    }
    // Ctrl/Cmd+K opens/closes the shell's palette from every view, the map included
    if ((e.ctrlKey || e.metaKey) && !e.altKey && String(e.key || '').toLowerCase() === 'k') {
      e.preventDefault();
      e.stopImmediatePropagation();
      if (S.cmdPal?.hidden) {
        if (window.ZL_CODE_SEARCH?.isOpen?.()) window.ZL_CODE_SEARCH.close?.(false);
        S.openCmdPalette?.();
      } else S.closeCmdPalette?.(true);
      return;
    }
    // Global code search modal gets priority over #zl-cmd-palette and the code viewer
    // (Esc/arrows/Tab work inside #zl-code-search-modal even when codeViewer=false, and
    // Ctrl/Cmd+Shift+F works globally from any view or open palette)
    const isCodeSearchKey = (e.ctrlKey || e.metaKey)
      && e.shiftKey
      && !e.altKey
      && String(e.key || '').toLowerCase() === 'f';
    if (
      window.ZL_CODE_SEARCH && window.ZL_CODE_SEARCH.handleKeydown
      && (hasCodeViewer() || isCodeSearchKey || Boolean(window.ZL_CODE_SEARCH.isOpen?.()))
      && window.ZL_CODE_SEARCH.handleKeydown(e)
    ) {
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
      // Sequence view gets priority over the code viewer so Escape closes
      // Sequence View before closing the code viewer
      if (window.ZL_SEQUENCE_VIEW && window.ZL_SEQUENCE_VIEW.handleKeydown && window.ZL_SEQUENCE_VIEW.handleKeydown(e)) {
        return;
      }
      // COBOL Intelligence modals/tooltips get priority over the code viewer so Escape
      // closes Para Tree / Data Flow cleanly before closing the code viewer
      if (window.ZL_COBOL_INTEL && window.ZL_COBOL_INTEL.handleKeydown && window.ZL_COBOL_INTEL.handleKeydown(e)) {
        return;
      }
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
    if (!document.body.classList.contains('zl-shell-active')) return;
    const tag = document.activeElement?.tagName || '';
    const inField = /INPUT|TEXTAREA|SELECT/.test(tag);
    const input = main?.querySelector('.zl-search-input, #zl-lin-input, #zl-home-ask-input');

    if (e.key === '?' && !inField && !e.ctrlKey && !e.metaKey && !e.altKey && S.toggleHelpPopover) {
      e.preventDefault();
      e.stopImmediatePropagation();
      S.toggleHelpPopover();
      return;
    }
    if (e.key === '/' && !inField) {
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
  const hasMapHash = /[#&](v|s|c|f)=/.test(location.hash);
  const hasCodeHash = hasCodeViewer() && /[#&]code=/.test(location.hash);
  // the first entry is replaced, not pushed: Back must not reach an entry
  // with no fragment, which reads as the map's root
  setView(initialHashView || (hasMapHash ? 'map' : 'home'), {
    fromHash: !!initialHashView || hasMapHash,
    preserveCode: hasCodeHash,
    replace: true,
    skipFit: hasMapHash,
  });
})();
