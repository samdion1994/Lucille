// lucille: Stitch shell router, URL hash sync, sidebar wiring,
// capture-phase keyboard guard, and initial boot.
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;
  const {
    SC, main, sidebar, openInMap, searchBoxHtml, bindSearchBox,
    pageOf, pagerHtml, bindPager,
  } = S;

  // ---------- View Switching & URL Hash Sync ----------
  const VALID_VIEWS = new Set([
    'home', 'metrics', 'domains', 'programs', 'resources', 'lineage',
    'crud', 'impact', 'transaction', 'screens', 'batch', 'status', 'mock', 'map',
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

  function parseViewHash() {
    const m = location.hash.match(/^#view=([a-z]+)$/);
    return m && VALID_VIEWS.has(m[1]) ? m[1] : null;
  }

  function setView(view, opts = {}) {
    if (!VALID_VIEWS.has(view)) view = 'home';
    const prevView = currentView;
    currentView = view;
    clearTimeout(mapFitTimer);
    mapFitTimer = null;
    if (prevView === 'home' && view !== 'home') S.cancelHomeAsk?.();
    S.closeEngineMenu?.(false);
    // a view's full-screen layer sits over the page: the view being left
    // takes it down (a link, the sidebar, Back or Forward)
    window.ZL_DROP_FULL_SCREEN?.(view);
    const isMap = view === 'map';
    document.body.classList.toggle('zl-shell-active', !isMap);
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
        const targetHash = '#view=' + view;
        if (location.hash !== targetHash) {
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

  // Every entry the shell writes is #view=<name>; any other entry (a map
  // selection, or the map's root, which has no fragment) is the map's.
  const followHistory = () => {
    const target = parseViewHash() || 'map';
    if (target !== currentView) setView(target, { fromHash: true });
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
    // Ctrl/Cmd+K opens/closes the shell's palette from every view, the map included
    if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      e.stopImmediatePropagation();
      if (S.cmdPal?.hidden) S.openCmdPalette?.();
      else S.closeCmdPalette?.(true);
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
  // the first entry is replaced, not pushed: Back must not reach an entry
  // with no fragment, which reads as the map's root
  setView(initialHashView || (hasMapHash ? 'map' : 'home'), {
    fromHash: !!initialHashView || hasMapHash,
    replace: true,
    skipFit: hasMapHash,
  });
})();
