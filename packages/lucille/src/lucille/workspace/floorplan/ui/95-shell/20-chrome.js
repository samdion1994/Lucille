// lucille: Stitch shell sidebar, main view container, collapse controller,
// and global Ctrl/Cmd+K command palette.
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;
  const {
    SC, h, hk, ICONS, projectName, files, nodes, routes, screens,
    flowById, getDeduplicatedBatchFlows, resourceItems, formatLangLabel,
    openInMap, playInMap, hasCodeViewer, openCode, resourceSourceInfo,
  } = S;

  // ---------- Build Sidebar, Backdrop, Main & Route Announcer ----------
  const SIDEBAR_KEY = 'zl-sidebar-collapsed';
  let userCollapsed = false;
  try { userCollapsed = localStorage.getItem(SIDEBAR_KEY) === '1'; } catch { /* ignore */ }
  const narrowMq = window.matchMedia('(max-width: 1024px)');
  const mobileMq = window.matchMedia('(max-width: 640px)');
  const collapsed = userCollapsed || narrowMq.matches;
  document.body.classList.add('zl-has-sidebar');
  if (collapsed) document.documentElement.classList.add('zl-side-collapsed');

  const logoSrc = document.querySelector('.brand .mark')?.getAttribute('src') || '';

  const sideBackdrop = document.createElement('div');
  sideBackdrop.id = 'zl-side-backdrop';
  sideBackdrop.className = 'zl-side-backdrop';
  sideBackdrop.hidden = true;

  const sidebar = document.createElement('aside');
  sidebar.id = 'zl-sidebar';
  sidebar.innerHTML = `
    <button id="zl-sidebar-toggle" type="button" aria-label="Toggle sidebar" aria-expanded="${!collapsed}" title="${collapsed ? 'Expand sidebar' : 'Collapse sidebar'}">
      ${collapsed ? ICONS.chevron_right : ICONS.chevron_left}
    </button>
    <div class="zl-side-top">
      <button type="button" class="zl-side-brand" id="zl-home-btn" title="${h(projectName)} — Home">
        ${logoSrc ? `<img src="${logoSrc}" alt="Lucille logo">` : ''}
        <span class="zl-side-brand-text">Lucille</span>
        <span class="zl-beta" title="Lucille is in beta: expect rough edges and changes">Beta</span>
      </button>
      <div class="zl-side-search-row">
        <button type="button" class="zl-side-search" id="zl-side-search-btn" title="Quick jump (Ctrl+K)" aria-label="Quick search (Ctrl+K)">
          ${ICONS.search}
          <span class="zl-nav-label">Quick jump…</span>
          <span class="zl-side-kbd">Ctrl+K</span>
        </button>
        ${hasCodeViewer() ? `<button type="button" class="zl-side-search zl-side-code-search" id="zl-side-code-search-btn" title="Search code (Ctrl+Shift+F)" aria-label="Search code">
          ${ICONS.code}
        </button>` : ''}
      </div>
      <div class="zl-nav-wrap" id="zl-nav-wrap">
        <nav class="zl-nav" aria-label="Primary Navigation">
          <div class="zl-nav-indicator" id="zl-nav-indicator" aria-hidden="true"></div>
          <div class="zl-nav-section zl-nav-section-first" aria-hidden="true">Explore</div>
          <button type="button" class="zl-nav-item" data-view="domains" title="Domains — Business areas">
            <span class="zl-nav-ico">${ICONS.domain}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Domains</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="programs" title="Programs — COBOL, JCL, Copybooks">
            <span class="zl-nav-ico">${ICONS.terminal}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Programs</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="resources" title="Resources — IMS, DB2, DATA">
            <span class="zl-nav-ico">${ICONS.folder_open}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Resources</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="screens" title="Screens — BMS maps &amp; UI">
            <span class="zl-nav-ico">${ICONS.screens}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Screens</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="transaction" title="Transactions — CICS, IMS entry">
            <span class="zl-nav-ico">${ICONS.swap_horiz}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Transactions</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="batch" title="Batch — JCL flows">
            <span class="zl-nav-ico">${ICONS.layers}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Batch</span></span>
          </button>
          <div class="zl-nav-section" aria-hidden="true">Analyze</div>
          <button type="button" class="zl-nav-item" data-view="lineage" title="Data Lineage — Dataset &amp; DB flow">
            <span class="zl-nav-ico">${ICONS.lineage}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Data Lineage</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="crud" title="CRUD Matrix — Who changes which data">
            <span class="zl-nav-ico">${ICONS.table_grid}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">CRUD Matrix</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="impact" title="Impact — What a change reaches">
            <span class="zl-nav-ico">${ICONS.impact}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Impact</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="metrics" title="Metrics — Lint &amp; graph health">
            <span class="zl-nav-ico">${ICONS.monitoring}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Metrics</span></span>
          </button>
          <div class="zl-nav-section" aria-hidden="true">Workspace</div>
          <button type="button" class="zl-nav-item" data-view="status" title="Status &amp; Options — Refresh &amp; auto-watch">
            <span class="zl-nav-ico">${ICONS.refresh}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Status &amp; Options <span class="zl-status-dot" id="zl-side-status-dot" aria-hidden="true"></span></span></span>
          </button>
        </nav>
      </div>
      <section class="zl-side-pinned" id="zl-side-pinned" aria-label="Pinned items" hidden>
        <button type="button" class="zl-side-pinned-hdr" id="zl-side-pinned-toggle" aria-expanded="true" aria-controls="zl-side-pinned-list">
          <span class="zl-side-pinned-ico" aria-hidden="true">${ICONS.pin}</span>
          <span class="zl-side-pinned-title">Pinned</span>
          <span class="zl-side-pinned-count" id="zl-side-pinned-count">0</span>
          <span class="zl-side-pinned-chev" aria-hidden="true">${ICONS.chevron_down}</span>
        </button>
        <div class="zl-side-pinned-list" id="zl-side-pinned-list"></div>
      </section>
    </div>
    <div class="zl-side-footer">
      <button type="button" class="zl-side-map-btn zl-side-map-primary" id="zl-map-btn" title="Explore full map">
        <span class="zl-map-ico">${ICONS.map}</span>
        <span class="zl-nav-label">Explore full map</span>
        <span class="zl-map-arrow">${ICONS.arrow_forward}</span>
      </button>
      <div class="zl-side-util-row">
        <button type="button" class="zl-side-map-btn zl-side-util-btn zl-side-shortcuts-btn" id="zl-shortcuts-btn" title="Keyboard shortcuts (?)" aria-label="Keyboard shortcuts (?)">
          <span class="zl-map-ico">${ICONS.keyboard}</span>
          <span class="zl-nav-label">Shortcuts</span>
        </button>
        ${!SC.exported ? `<button type="button" class="zl-side-map-btn zl-side-util-btn" id="zl-export-btn" title="Export shareable HTML" aria-label="Export shareable HTML">
          <span class="zl-map-ico">${ICONS.export_ico}</span>
          <span class="zl-nav-label">Export HTML</span>
        </button>` : ''}
      </div>
    </div>
  `;

  const main = document.createElement('main');
  main.id = 'zl-shell-main';
  main.tabIndex = -1;

  const routeAnnouncer = document.createElement('div');
  routeAnnouncer.id = 'zl-route-announcer';
  routeAnnouncer.className = 'zl-sr-only';
  routeAnnouncer.setAttribute('role', 'status');
  routeAnnouncer.setAttribute('aria-live', 'polite');
  routeAnnouncer.setAttribute('aria-atomic', 'true');

  const shellToast = document.createElement('div');
  shellToast.id = 'zl-shell-toast';
  shellToast.className = 'zl-shell-toast';
  shellToast.setAttribute('role', 'status');
  shellToast.setAttribute('aria-live', 'polite');
  shellToast.setAttribute('aria-atomic', 'true');
  shellToast.hidden = true;

  document.body.appendChild(sideBackdrop);
  document.body.appendChild(sidebar);
  document.body.appendChild(main);
  document.body.appendChild(routeAnnouncer);
  document.body.appendChild(shellToast);

  let announceTimer = null;
  function announceRoute(text) {
    if (!routeAnnouncer || !text) return;
    clearTimeout(announceTimer);
    routeAnnouncer.textContent = '';
    announceTimer = setTimeout(() => {
      routeAnnouncer.textContent = String(text);
    }, 20);
  }

  // Show bottom scroll-fade cue whenever .zl-nav overflows vertically
  const navWrapEl = sidebar.querySelector('#zl-nav-wrap');
  const navEl = sidebar.querySelector('.zl-nav');
  const navIndicatorEl = sidebar.querySelector('#zl-nav-indicator');
  let navSyncTimer = null;
  function syncNavFade() {
    if (!navWrapEl || !navEl) return;
    const more = navEl.scrollHeight > navEl.clientHeight + 2
      && navEl.scrollTop + navEl.clientHeight < navEl.scrollHeight - 2;
    navWrapEl.classList.toggle('has-more', more);
  }
  function positionNavIndicator(activeBtn) {
    if (!navIndicatorEl) return;
    if (!activeBtn) {
      navIndicatorEl.classList.remove('is-visible');
      return;
    }
    const top = activeBtn.offsetTop + 6;
    const height = Math.max(16, (activeBtn.offsetHeight || 34) - 12);
    navIndicatorEl.style.transform = `translateY(${top}px)`;
    navIndicatorEl.style.height = `${height}px`;
    navIndicatorEl.classList.add('is-visible');
  }
  function updateNavIndicator() {
    positionNavIndicator(sidebar.querySelector('.zl-nav-item.active'));
    syncNavFade();
  }
  function syncSidebarActive(view, opts = {}) {
    const activeBtn = sidebar.querySelector(`.zl-nav-item[data-view="${view}"]`);
    positionNavIndicator(activeBtn);
    if (activeBtn && opts.scroll !== false && typeof activeBtn.scrollIntoView === 'function') {
      try {
        activeBtn.scrollIntoView({
          block: 'nearest',
          behavior: S.prefersReducedMotion?.() ? 'auto' : 'smooth',
        });
      } catch {
        try { activeBtn.scrollIntoView({ block: 'nearest' }); } catch { /* ignore */ }
      }
    }
    requestAnimationFrame(updateNavIndicator);
  }
  if (navEl) {
    navEl.addEventListener('scroll', syncNavFade, { passive: true });
    window.addEventListener('resize', updateNavIndicator);
    if (typeof ResizeObserver === 'function') {
      try {
        const navResizeObs = new ResizeObserver(() => {
          requestAnimationFrame(updateNavIndicator);
        });
        navResizeObs.observe(navEl);
      } catch { /* ignore */ }
    }
    requestAnimationFrame(syncNavFade);
  }
  sidebar.addEventListener('transitionend', (ev) => {
    if (ev.target !== sidebar) return;
    if (
      !ev.propertyName
      || ev.propertyName === 'width'
      || ev.propertyName === 'padding'
      || ev.propertyName === 'padding-left'
      || ev.propertyName === 'transform'
    ) {
      requestAnimationFrame(updateNavIndicator);
    }
  });

  // ---------- Collapsible Sidebar Pinned Watchlist ----------
  const pinnedSec = sidebar.querySelector('#zl-side-pinned');
  const pinnedToggle = sidebar.querySelector('#zl-side-pinned-toggle');
  const pinnedCountEl = sidebar.querySelector('#zl-side-pinned-count');
  const pinnedListEl = sidebar.querySelector('#zl-side-pinned-list');
  let pinnedExpanded = true;

  function renderPinnedSidebar() {
    if (!pinnedSec || !pinnedListEl) return;
    const items = S.getPinnedItems?.() || [];
    if (!items.length) {
      pinnedSec.hidden = true;
      pinnedListEl.innerHTML = '';
      if (pinnedCountEl) pinnedCountEl.textContent = '0';
      requestAnimationFrame(updateNavIndicator);
      return;
    }
    pinnedSec.hidden = false;
    if (pinnedCountEl) pinnedCountEl.textContent = String(items.length);
    pinnedListEl.hidden = !pinnedExpanded;
    pinnedSec.classList.toggle('is-collapsed', !pinnedExpanded);
    pinnedToggle?.setAttribute('aria-expanded', pinnedExpanded ? 'true' : 'false');
    pinnedListEl.innerHTML = items.map((it, i) => `
      <div class="zl-side-pinned-row">
        <button type="button" class="zl-side-pinned-go" data-pin-go="${i}" title="${hk(it.sub ? `${it.label} — ${it.sub}` : it.label)}">
          <span class="zl-side-pinned-name zl-trunc">${h(it.label)}</span>
          <span class="zl-side-pinned-kind">${h(it.kind || 'Item')}</span>
        </button>
        <button type="button" class="zl-side-pinned-rm" data-pin-rm="${i}" aria-label="Unpin ${hk(it.label)}" title="Unpin ${hk(it.label)}">×</button>
      </div>
    `).join('');
    pinnedListEl.querySelectorAll('[data-pin-go]').forEach((b) => {
      b.addEventListener('click', () => {
        const target = items[+b.dataset.pinGo];
        if (!target) return;
        closeMobileDrawer(false);
        S.openPinnedItem?.(target);
      });
    });
    pinnedListEl.querySelectorAll('[data-pin-rm]').forEach((b) => {
      b.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        const target = items[+b.dataset.pinRm];
        if (target) S.togglePin?.(target);
      });
    });
    requestAnimationFrame(updateNavIndicator);
  }

  pinnedToggle?.addEventListener('click', () => {
    pinnedExpanded = !pinnedExpanded;
    renderPinnedSidebar();
  });

  // ---------- Sidebar Collapse & Mobile Overlay Drawer Controller ----------
  const toggleBtn = document.getElementById('zl-sidebar-toggle');
  let backdropHideTimer = null;
  function syncMobileBackdrop(isExpanded) {
    const showDrawer = Boolean(mobileMq.matches && isExpanded);
    document.documentElement.classList.toggle('zl-side-drawer-open', showDrawer);
    clearTimeout(backdropHideTimer);
    if (showDrawer) {
      sideBackdrop.hidden = false;
      if (S.prefersReducedMotion?.()) {
        sideBackdrop.classList.add('is-open');
      } else {
        requestAnimationFrame(() => sideBackdrop.classList.add('is-open'));
      }
    } else if (!sideBackdrop.hidden) {
      sideBackdrop.classList.remove('is-open');
      if (S.prefersReducedMotion?.()) {
        sideBackdrop.hidden = true;
      } else {
        backdropHideTimer = setTimeout(() => {
          if (!sideBackdrop.classList.contains('is-open')) sideBackdrop.hidden = true;
        }, 200);
      }
    }
  }
  function isMobileDrawerOpen() {
    return Boolean(mobileMq.matches && !document.documentElement.classList.contains('zl-side-collapsed'));
  }
  function applyCollapsed(next, persist) {
    document.documentElement.classList.toggle('zl-side-collapsed', next);
    if (toggleBtn) {
      toggleBtn.innerHTML = next ? ICONS.chevron_right : ICONS.chevron_left;
      toggleBtn.setAttribute('aria-expanded', String(!next));
      toggleBtn.setAttribute('title', next ? 'Expand sidebar' : 'Collapse sidebar');
    }
    syncMobileBackdrop(!next);
    if (persist && !mobileMq.matches) {
      userCollapsed = next;
      try { localStorage.setItem(SIDEBAR_KEY, next ? '1' : '0'); } catch { /* ignore */ }
    }
    requestAnimationFrame(updateNavIndicator);
    clearTimeout(navSyncTimer);
    navSyncTimer = setTimeout(() => {
      requestAnimationFrame(updateNavIndicator);
    }, 220);
    if (!mobileMq.matches && S.getCurrentView?.() === 'map') {
      S.scheduleMapFit?.(220);
    }
  }
  function closeMobileDrawer(restoreFocus = false) {
    if (!isMobileDrawerOpen()) return false;
    applyCollapsed(true, false);
    if (restoreFocus && toggleBtn && toggleBtn.isConnected) {
      try { toggleBtn.focus({ preventScroll: true }); } catch { /* ignore */ }
    }
    return true;
  }
  toggleBtn?.addEventListener('click', () => {
    const next = !document.documentElement.classList.contains('zl-side-collapsed');
    applyCollapsed(next, !mobileMq.matches);
  });
  sideBackdrop.addEventListener('click', () => closeMobileDrawer(false));
  narrowMq.addEventListener('change', (ev) => {
    applyCollapsed(ev.matches ? true : userCollapsed, false);
  });
  mobileMq.addEventListener('change', () => {
    const isCollapsed = document.documentElement.classList.contains('zl-side-collapsed');
    syncMobileBackdrop(!isCollapsed);
    requestAnimationFrame(updateNavIndicator);
  });

  // ---------- Global Shell Command Palette (Ctrl/Cmd+K) ----------
  const cmdPal = document.createElement('div');
  cmdPal.id = 'zl-cmd-palette';
  cmdPal.hidden = true;
  cmdPal.innerHTML = `
    <div class="zl-cmd-box" role="dialog" aria-modal="true" aria-label="Quick search">
      <div class="zl-cmd-in">
        ${ICONS.search}
        <input id="zl-cmd-input" type="text" role="combobox" aria-label="Quick search" aria-autocomplete="list" aria-expanded="false" aria-controls="zl-cmd-results" placeholder="Jump to view, domain, program, resource, transaction, screen, or batch…" autocomplete="off" spellcheck="false">
      </div>
      <div class="zl-cmd-results" id="zl-cmd-results" role="listbox" aria-label="Search results"></div>
      <div class="zl-cmd-foot">
        <span id="zl-cmd-foot-hint">${hasCodeViewer() ? '↑↓ navigate · ↵ open · ⇧↵ source · esc close' : '↑↓ navigate · ↵ open · esc close'}</span>
        <span>Ctrl+K</span>
      </div>
    </div>
  `;
  document.body.appendChild(cmdPal);
  const cmdInput = document.getElementById('zl-cmd-input');
  const cmdResults = document.getElementById('zl-cmd-results');
  const cmdFootHint = document.getElementById('zl-cmd-foot-hint');
  let cmdPrevFocus = null;
  let cmdIndexCache = null;

  const VIEW_NAV_ITEMS = [
    { view: 'home', label: 'Home', sub: `${projectName} overview & search` },
    { view: 'metrics', label: 'Metrics', sub: 'Lint & graph health' },
    { view: 'domains', label: 'Domains', sub: 'Business areas' },
    { view: 'programs', label: 'Programs', sub: 'COBOL, JCL, Copybooks' },
    { view: 'resources', label: 'Resources', sub: 'IMS, DB2, VSAM datasets' },
    { view: 'lineage', label: 'Data Lineage', sub: 'Dataset & DB flow' },
    { view: 'crud', label: 'CRUD Matrix', sub: 'Who changes which data' },
    { view: 'impact', label: 'Impact', sub: 'What a change reaches' },
    { view: 'screens', label: 'Screens', sub: 'BMS maps & 3270 UI' },
    { view: 'transaction', label: 'Transactions', sub: 'CICS, IMS entry points' },
    { view: 'batch', label: 'Batch', sub: 'JCL job flows & chains' },
    { view: 'status', label: 'Status & Options', sub: 'Refresh & auto-watch' },
    { view: 'map', label: 'Explore Full Map', sub: 'Interactive architecture map' },
  ];

  function getCmdIndex() {
    if (!cmdIndexCache) {
      const viewEntries = VIEW_NAV_ITEMS.map((v) => ({
        key: `view:${v.view}`,
        kind: 'View',
        label: v.label,
        sub: v.sub,
        run: () => S.setView?.(v.view),
      }));
      if (hasCodeViewer()) {
        viewEntries.push({
          key: 'action:code-search',
          kind: 'Action',
          label: 'Search Code',
          sub: 'Workspace-wide code search (Ctrl+Shift+F)',
          run: () => {
            if (typeof window.ZL_OPEN_CODE_SEARCH === 'function') window.ZL_OPEN_CODE_SEARCH('');
            else if (typeof window.ZL_CODE_SEARCH?.open === 'function') window.ZL_CODE_SEARCH.open('');
          },
        });
      }
      cmdIndexCache = [
        ...viewEntries,
        ...nodes.filter((n) => n.id?.startsWith('area.')).map((n) => ({
          key: `domain:${n.id}`,
          kind: 'Domain',
          label: String(n.label || n.id || ''),
          sub: String(n.summary || ''),
          view: 'map',
          run: () => openInMap('n:' + n.id),
        })),
        ...files.map((f) => ({
          key: `file:${f.p}`,
          kind: String(formatLangLabel(f.l || f.kind || 'File') || 'File'),
          label: String(f.name || (f.p || '').split('/').pop() || ''),
          sub: String(f.p || ''),
          view: 'programs',
          detail: f.p,
          codePath: f.p,
          run: () => {
            S.setView?.('programs', { skipRender: true, skipPush: true });
            S.renderProgramDetail?.({
              path: f.p,
              name: f.name || f.p.split('/').pop(),
              lang: (f.l || f.kind || '').toUpperCase(),
              desc: f.d || '',
              loc: f.loc || 0,
            }, S.views.programs);
          },
        })),
        ...resourceItems().map((it) => {
          const src = resourceSourceInfo(it);
          const resKey = typeof S.resourceDetailKey === 'function'
            ? S.resourceDetailKey(it)
            : (it.id && it.id !== 'n:' ? it.id : `${it.type || 'RES'}:${it.name || ''}`);
          return {
            key: `res:${resKey}`,
            kind: String(it.badge || it.type || 'Resource'),
            label: String(it.name || ''),
            sub: String(it.usage || ''),
            view: 'resources',
            detail: resKey,
            codePath: src?.path || '',
            codeLine: src?.line || 1,
            run: () => {
              S.setView?.('resources', { skipRender: true, skipPush: true });
              S.renderResourceDetail?.(it, {});
            },
          };
        }),
        ...routes.map((r) => ({
          key: `tx:${r.p}:${r.f || ''}`,
          kind: 'Transaction',
          label: String(r.p || ''),
          sub: String(r.d || r.f || ''),
          view: 'transaction',
          codePath: r.f || '',
          codeLine: r.l || 1,
          run: () => {
            const fid = 'tran.' + r.p;
            if (flowById.has(fid)) playInMap(fid);
            else openInMap('f:' + r.f);
          },
        })),
        ...screens.map((s) => {
          const scrKey = String(s.id || s.file || s.entry || s.name || '').trim();
          const hasBms = Array.isArray(s.bms_maps) && s.bms_maps.length > 0;
          return {
            key: `scr:${scrKey}`,
            kind: 'Screen',
            label: String(s.name || s.url || ''),
            sub: String(s.url || s.file || ''),
            view: 'screens',
            detail: hasBms ? scrKey : '',
            codePath: s.file || '',
            run: () => {
              if (s.journey && flowById.has(s.journey)) playInMap(s.journey);
              else openInMap('f:' + s.file);
            },
          };
        }),
        ...getDeduplicatedBatchFlows().map((fl) => ({
          key: `batch:${fl.id}`,
          kind: 'Batch',
          label: String((fl.id || '').replace(/^(all\.)?(job|chain)\./, '')),
          sub: String(fl.title || fl.description || ''),
          view: 'batch',
          codePath: fl.about || (fl.steps?.[0]?.ref?.startsWith('f:') ? fl.steps[0].ref.slice(2) : ''),
          run: () => playInMap(fl.id),
        })),
      ];
    }
    return cmdIndexCache;
  }

  let cmdMatches = [];
  let cmdActive = 0;
  let lastPointerX = -1;
  let lastPointerY = -1;

  function closeCmdPalette(restoreFocus = false) {
    if (cmdPal.hidden) return;
    cmdPal.hidden = true;
    cmdInput.setAttribute('aria-expanded', 'false');
    cmdInput.removeAttribute('aria-activedescendant');
    if (restoreFocus && cmdPrevFocus && cmdPrevFocus.isConnected) {
      try { cmdPrevFocus.focus({ preventScroll: true }); } catch { /* ignore */ }
    }
    cmdPrevFocus = null;
  }

  function syncCmdActive(scroll = true) {
    const items = cmdResults.querySelectorAll('.zl-cmd-item[data-cidx]');
    let activeEl = null;
    items.forEach((el) => {
      const on = +el.dataset.cidx === cmdActive;
      el.classList.toggle('active', on);
      el.setAttribute('aria-selected', on ? 'true' : 'false');
      if (on) activeEl = el;
    });
    if (activeEl) {
      cmdInput.setAttribute('aria-activedescendant', activeEl.id);
      if (scroll && typeof activeEl.scrollIntoView === 'function') {
        activeEl.scrollIntoView({ block: 'nearest' });
      }
    } else {
      cmdInput.removeAttribute('aria-activedescendant');
    }
  }

  function toPinPayload(item) {
    return {
      key: item.key,
      label: item.label,
      sub: item.sub || '',
      kind: item.rawKind || item.kind || 'Item',
      view: item.view || '',
      detail: item.detail || '',
      codePath: item.codePath || '',
    };
  }

  function runCmdItem(item) {
    if (!item) return;
    if (item.kind !== 'View' && item.kind !== 'Action') {
      S.recordRecent?.({
        key: item.key,
        kind: item.rawKind || item.kind,
        label: item.label,
        sub: item.sub,
        view: item.view || '',
        detail: item.detail != null ? String(item.detail) : '',
        codePath: item.codePath,
        codeLine: item.codeLine,
        run: item.run,
      });
    }
    item.run?.();
  }

  function renderCmdList() {
    const q = cmdInput.value.trim().toLowerCase();
    // an exact name first, then names that start with the text, then the rest (stable within each)
    const cmdRank = (x) => {
      const l = String(x.label || '').toLowerCase();
      return l === q ? 0 : l.startsWith(q) ? 1 : l.includes(q) ? 2 : 3;
    };
    const idx = getCmdIndex();
    const pinnedEntries = (S.getPinnedItems?.() || []).map((p) => ({
      ...p,
      rawKind: p.kind || 'Item',
      kind: `Pinned · ${p.kind || 'Item'}`,
      isPinnedEntry: true,
      run: () => S.openPinnedItem?.(p),
    }));
    const pinnedKeys = new Set(pinnedEntries.map((p) => p.key));
    if (q) {
      const matchesQuery = (x) => String(x.label || '').toLowerCase().includes(q)
        || String(x.sub || '').toLowerCase().includes(q)
        || String(x.kind || '').toLowerCase().includes(q)
        || String(x.rawKind || '').toLowerCase().includes(q);
      const pinnedHits = pinnedEntries.filter(matchesQuery);
      const pinnedHitKeys = new Set(pinnedHits.map((p) => p.key));
      const cmdFound = idx.filter((x) => !pinnedHitKeys.has(x.key) && matchesQuery(x));
      const combined = [...pinnedHits, ...cmdFound];
      cmdMatches = combined
        .map((x, i) => [cmdRank(x), x.isPinnedEntry ? 0 : 1, i, x])
        .sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2])
        .map((e) => e[3])
        .slice(0, 24);
    } else {
      const recent = (S.getRecentItems?.() || [])
        .filter((r) => typeof r.run === 'function' && !pinnedKeys.has(r.key))
        .map((r) => ({
          ...r,
          rawKind: r.kind,
          kind: `Recent · ${r.kind}`,
        }));
      const seenKeys = new Set([...pinnedKeys, ...recent.map((r) => r.key)]);
      const rest = idx.filter((x) => !seenKeys.has(x.key));
      cmdMatches = [...pinnedEntries, ...recent, ...rest].slice(0, 24);
    }
    if (cmdActive >= cmdMatches.length) cmdActive = 0;
    const cvEnabled = hasCodeViewer();
    cmdResults.innerHTML = cmdMatches.map((m, i) => {
      const badgeCls = m.isPinnedEntry
        ? 'zl-badge'
        : (m.kind === 'View' || m.kind === 'Action' ? 'zl-badge blue' : 'zl-badge muted');
      const btn = `<button type="button" id="zl-cmd-opt-${i}" role="option" aria-selected="${i === cmdActive ? 'true' : 'false'}" class="zl-cmd-item ${i === cmdActive ? 'active' : ''}" data-cidx="${i}">
        <span class="zl-trunc"><strong class="zl-mono">${h(m.label)}</strong> <span class="zl-cmd-sub">${h(m.sub)}</span></span>
        <span class="${badgeCls}">${h(m.kind)}</span>
      </button>`;
      const canPin = Boolean(m.key && m.kind !== 'View' && m.kind !== 'Action' && m.rawKind !== 'View' && m.rawKind !== 'Action');
      const hasCodeBtn = Boolean(cvEnabled && m.codePath);
      if (!canPin && !hasCodeBtn) return btn;
      const pinned = canPin && Boolean(S.isPinned?.(m.key));
      const pinBtn = canPin
        ? `<button type="button" class="zl-inline-code-btn zl-cmd-pin-btn ${pinned ? 'is-pinned' : ''}" data-cmd-pin="${i}" aria-pressed="${pinned ? 'true' : 'false'}" title="${pinned ? `Unpin ${hk(m.label)}` : `Pin ${hk(m.label)} to sidebar`}" aria-label="${pinned ? `Unpin ${hk(m.label)}` : `Pin ${hk(m.label)}`}">${ICONS.pin}</button>`
        : '';
      const codeBtn = hasCodeBtn
        ? `<button type="button" class="zl-inline-code-btn zl-cmd-code-btn" data-cmd-code="${i}" title="View source of ${hk(m.codePath)} (Shift+Enter)" aria-label="View source of ${hk(m.label)}">${ICONS.code}</button>`
        : '';
      return `<div class="zl-cmd-row">${btn}${pinBtn}${codeBtn}</div>`;
    }).join('') || '<div class="zl-empty" style="padding:24px;">No matching items.</div>';
    syncCmdActive(true);
    cmdResults.querySelectorAll('[data-cidx]').forEach((b) => b.addEventListener('click', () => {
      const item = cmdMatches[+b.dataset.cidx];
      closeCmdPalette(false);
      runCmdItem(item);
    }));
    cmdResults.querySelectorAll('[data-cmd-pin]').forEach((b) => b.addEventListener('click', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      const item = cmdMatches[+b.dataset.cmdPin];
      if (!item) return;
      S.togglePin?.(toPinPayload(item));
      try { cmdInput.focus(); } catch { /* ignore */ }
    }));
    cmdResults.querySelectorAll('[data-cmd-code]').forEach((b) => b.addEventListener('click', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      const item = cmdMatches[+b.dataset.cmdCode];
      const prev = cmdPrevFocus;
      closeCmdPalette(false);
      if (item && item.codePath) openCode(item.codePath, { line: item.codeLine || 1, label: item.label, triggerEl: prev || undefined });
    }));
  }

  cmdResults.addEventListener('mousemove', (ev) => {
    if (ev.clientX === lastPointerX && ev.clientY === lastPointerY) return;
    lastPointerX = ev.clientX;
    lastPointerY = ev.clientY;
    const itemBtn = ev.target?.closest?.('.zl-cmd-item[data-cidx]');
    if (!itemBtn) return;
    const nextIdx = +itemBtn.dataset.cidx;
    if (Number.isFinite(nextIdx) && nextIdx !== cmdActive && nextIdx >= 0 && nextIdx < cmdMatches.length) {
      cmdActive = nextIdx;
      syncCmdActive(false);
    }
  });

  function openCmdPalette() {
    closeMobileDrawer(false);
    closeShortcutsModal(false);
    cmdPrevFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    if (cmdFootHint) {
      cmdFootHint.textContent = hasCodeViewer()
        ? '↑↓ navigate · ↵ open · ⇧↵ source · esc close'
        : '↑↓ navigate · ↵ open · esc close';
    }
    cmdPal.hidden = false;
    cmdInput.setAttribute('aria-expanded', 'true');
    cmdInput.value = '';
    cmdActive = 0;
    lastPointerX = -1;
    lastPointerY = -1;
    renderCmdList();
    cmdInput.focus();
  }

  document.getElementById('zl-side-search-btn')?.addEventListener('click', () => openCmdPalette());
  document.getElementById('zl-side-code-search-btn')?.addEventListener('click', (ev) => {
    if (!hasCodeViewer()) return;
    closeMobileDrawer(false);
    const triggerEl = ev.currentTarget;
    if (typeof window.ZL_OPEN_CODE_SEARCH === 'function') {
      window.ZL_OPEN_CODE_SEARCH('', { triggerEl });
    } else if (typeof window.ZL_CODE_SEARCH?.open === 'function') {
      window.ZL_CODE_SEARCH.open('', { triggerEl });
    } else {
      SC.toast?.('Code search is not available in this view.');
    }
  });
  cmdInput.addEventListener('input', () => { cmdActive = 0; renderCmdList(); });
  cmdInput.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229) return; // an IME is composing: its Enter confirms text
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (cmdMatches.length) { cmdActive = (cmdActive + 1) % cmdMatches.length; syncCmdActive(true); }
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (cmdMatches.length) { cmdActive = (cmdActive - 1 + cmdMatches.length) % cmdMatches.length; syncCmdActive(true); }
    } else if (e.key === 'Enter' && cmdMatches[cmdActive]) {
      e.preventDefault();
      const it = cmdMatches[cmdActive];
      const prev = cmdPrevFocus;
      closeCmdPalette(false);
      if (e.shiftKey && hasCodeViewer() && it.codePath) openCode(it.codePath, { line: it.codeLine || 1, label: it.label, triggerEl: prev || undefined });
      else runCmdItem(it);
    } else if (e.key === 'Escape') {
      e.preventDefault();
      closeCmdPalette(true);
    }
  });
  cmdPal.addEventListener('click', (e) => { if (e.target === cmdPal) closeCmdPalette(true); });
  cmdPal.addEventListener('keydown', (e) => { e.stopPropagation(); });

  // ---------- Keyboard Shortcuts Cheat Sheet Modal (?) ----------
  const SHORTCUT_GROUPS = [
    {
      title: 'Navigation & Views',
      items: [
        { keys: ['Ctrl+K'], desc: 'Quick jump to views, programs, pinned & recent' },
        { keys: ['?'], desc: 'Toggle keyboard shortcuts cheat sheet' },
        { keys: ['Esc'], desc: 'Close overlay, drawer, or step back from detail' },
        { keys: ['Alt+←'], desc: 'Return to list from a detail view' },
      ],
    },
    {
      title: 'Lists & Details',
      items: [
        { keys: ['/'], desc: 'Focus search or filter input' },
        { keys: ['↑', '↓'], desc: 'Move focus across table rows' },
        { keys: ['Home', 'End'], desc: 'Jump to first or last visible row' },
        { keys: ['Enter'], desc: 'Open focused row' },
        { keys: ['[', ']'], desc: 'Previous / next page' },
      ],
    },
    {
      title: 'Interactive Map & Diagrams',
      items: [
        { keys: ['+', '−'], desc: 'Zoom in / zoom out' },
        { keys: ['F', '0'], desc: 'Fit map or reset camera view' },
        { keys: ['Drag', 'Wheel'], desc: 'Pan and zoom canvas' },
        { keys: ['←', '→'], desc: 'Step through active flow walkthrough' },
      ],
    },
    {
      title: 'Search & Code Viewer',
      codeViewerOnly: true,
      items: [
        { keys: ['Ctrl+Shift+F'], desc: 'Workspace-wide code search' },
        { keys: ['Shift+Enter'], desc: 'Open source directly from Quick jump' },
        { keys: ['Ctrl+F'], desc: 'Find inside open source file' },
        { keys: ['Ctrl+G'], desc: 'Jump to line number in source file' },
      ],
    },
  ];

  function renderShortcutsGroupsHtml() {
    const cvOn = hasCodeViewer();
    return SHORTCUT_GROUPS
      .filter((g) => !g.codeViewerOnly || cvOn)
      .map((g) => `
          <section class="zl-shortcuts-group">
            <h3>${h(g.title)}</h3>
            <ul class="zl-shortcuts-list">
              ${g.items.map((it) => `
                <li>
                  <span class="zl-shortcuts-desc">${h(it.desc)}</span>
                  <span class="zl-shortcuts-keys">${it.keys.map((k) => `<kbd class="zl-kbd">${h(k)}</kbd>`).join('<span class="zl-kbd-sep">/</span>')}</span>
                </li>
              `).join('')}
            </ul>
          </section>
        `).join('');
  }

  const shortcutsModal = document.createElement('div');
  shortcutsModal.id = 'zl-shortcuts-modal';
  shortcutsModal.className = 'zl-shortcuts-modal';
  shortcutsModal.hidden = true;
  shortcutsModal.innerHTML = `
    <div class="zl-shortcuts-box" role="dialog" aria-modal="true" aria-labelledby="zl-shortcuts-title">
      <div class="zl-shortcuts-hdr">
        <div class="zl-shortcuts-hdr-left">
          <span class="zl-shortcuts-ico" aria-hidden="true">${ICONS.keyboard}</span>
          <h2 id="zl-shortcuts-title">Keyboard Shortcuts</h2>
        </div>
        <button type="button" class="zl-shortcuts-close" id="zl-shortcuts-close" aria-label="Close keyboard shortcuts" title="Close (Esc)">${ICONS.close}</button>
      </div>
      <div class="zl-shortcuts-body" id="zl-shortcuts-body">
        ${renderShortcutsGroupsHtml()}
      </div>
      <div class="zl-shortcuts-foot">
        <span>Press <kbd class="zl-kbd">Esc</kbd> or <kbd class="zl-kbd">?</kbd> to close</span>
        <span>${h(projectName)}</span>
      </div>
    </div>
  `;
  document.body.appendChild(shortcutsModal);

  const shortcutsBodyEl = shortcutsModal.querySelector('#zl-shortcuts-body');
  const shortcutsCloseBtn = shortcutsModal.querySelector('#zl-shortcuts-close');
  let shortcutsPrevFocus = null;
  let shortcutsOpenRaf1 = null;
  let shortcutsOpenRaf2 = null;
  let shortcutsCloseTimer = null;

  function cancelShortcutsAnims() {
    if (shortcutsOpenRaf1 !== null && typeof cancelAnimationFrame === 'function') {
      cancelAnimationFrame(shortcutsOpenRaf1);
      shortcutsOpenRaf1 = null;
    }
    if (shortcutsOpenRaf2 !== null && typeof cancelAnimationFrame === 'function') {
      cancelAnimationFrame(shortcutsOpenRaf2);
      shortcutsOpenRaf2 = null;
    }
    clearTimeout(shortcutsCloseTimer);
    shortcutsCloseTimer = null;
  }

  function isShortcutsModalOpen() {
    return !shortcutsModal.hidden && (
      shortcutsModal.classList.contains('is-open')
      || shortcutsOpenRaf1 !== null
      || shortcutsOpenRaf2 !== null
    );
  }

  function openShortcutsModal(triggerEl = null) {
    closeMobileDrawer(false);
    closeCmdPalette(false);
    cancelShortcutsAnims();
    if (shortcutsBodyEl) shortcutsBodyEl.innerHTML = renderShortcutsGroupsHtml();
    shortcutsPrevFocus = triggerEl instanceof HTMLElement
      ? triggerEl
      : (document.activeElement instanceof HTMLElement ? document.activeElement : null);
    shortcutsModal.hidden = false;
    if (S.prefersReducedMotion?.() || typeof requestAnimationFrame !== 'function') {
      shortcutsModal.classList.add('is-open');
    } else {
      shortcutsModal.classList.remove('is-open');
      shortcutsOpenRaf1 = requestAnimationFrame(() => {
        shortcutsOpenRaf1 = null;
        shortcutsOpenRaf2 = requestAnimationFrame(() => {
          shortcutsOpenRaf2 = null;
          if (!shortcutsModal.hidden) shortcutsModal.classList.add('is-open');
        });
      });
    }
    try { shortcutsCloseBtn?.focus({ preventScroll: true }); } catch { /* ignore */ }
  }

  function finishShortcutsHide() {
    clearTimeout(shortcutsCloseTimer);
    shortcutsCloseTimer = null;
    if (!shortcutsModal.classList.contains('is-open')) {
      shortcutsModal.hidden = true;
    }
  }

  function closeShortcutsModal(restoreFocus = false) {
    if (shortcutsModal.hidden) return;
    cancelShortcutsAnims();
    const prev = shortcutsPrevFocus;
    shortcutsPrevFocus = null;
    shortcutsModal.classList.remove('is-open');
    if (S.prefersReducedMotion?.()) {
      shortcutsModal.hidden = true;
    } else {
      shortcutsCloseTimer = setTimeout(finishShortcutsHide, 190);
    }
    if (restoreFocus && prev && prev.isConnected) {
      try { prev.focus({ preventScroll: true }); } catch { /* ignore */ }
    }
  }

  shortcutsModal.addEventListener('transitionend', (ev) => {
    if (ev.target === shortcutsModal && !shortcutsModal.classList.contains('is-open')) {
      finishShortcutsHide();
    }
  });
  shortcutsCloseBtn?.addEventListener('click', () => closeShortcutsModal(true));
  shortcutsModal.addEventListener('click', (e) => {
    if (e.target === shortcutsModal) closeShortcutsModal(true);
  });
  shortcutsModal.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' || e.key === '?') {
      e.preventDefault();
      e.stopPropagation();
      closeShortcutsModal(true);
      return;
    }
    if (e.key === 'Tab') {
      const focusables = [...shortcutsModal.querySelectorAll('button:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])')]
        .filter((el) => !el.hidden && el.offsetParent !== null);
      if (focusables.length) {
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (e.shiftKey && (document.activeElement === first || !shortcutsModal.contains(document.activeElement))) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && (document.activeElement === last || !shortcutsModal.contains(document.activeElement))) {
          e.preventDefault();
          first.focus();
        }
      }
    }
    e.stopPropagation();
  });

  document.getElementById('zl-shortcuts-btn')?.addEventListener('click', (ev) => {
    openShortcutsModal(ev.currentTarget);
  });

  S.onPinnedChange?.(() => {
    renderPinnedSidebar();
    if (!cmdPal.hidden) renderCmdList();
  });
  renderPinnedSidebar();

  S.sidebar = sidebar;
  S.main = main;
  S.cmdPal = cmdPal;
  S.cmdInput = cmdInput;
  S.shortcutsModal = shortcutsModal;
  S.announceRoute = announceRoute;
  S.syncSidebarActive = syncSidebarActive;
  S.updateNavIndicator = updateNavIndicator;
  S.closeMobileDrawer = closeMobileDrawer;
  S.isMobileDrawerOpen = isMobileDrawerOpen;
  S.openCmdPalette = openCmdPalette;
  S.closeCmdPalette = closeCmdPalette;
  S.getCmdIndex = getCmdIndex;
  S.openShortcutsModal = openShortcutsModal;
  S.closeShortcutsModal = closeShortcutsModal;
  S.isShortcutsModalOpen = isShortcutsModalOpen;
})();
