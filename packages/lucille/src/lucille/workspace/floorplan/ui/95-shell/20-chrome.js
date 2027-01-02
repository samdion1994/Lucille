// lucille: Stitch shell sidebar, main view container, collapse controller,
// and global Ctrl/Cmd+K command palette.
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;
  const {
    SC, h, hk, ICONS, projectName, files, nodes, routes, screens,
    flowById, getDeduplicatedBatchFlows, resourceItems, formatLangLabel,
    openInMap, playInMap, hasCodeViewer, openCode, openCodeSearch, resourceSourceInfo,
  } = S;

  function launchCodeSearch(query = '', triggerEl = undefined) {
    const q = String(query ?? '');
    const opts = triggerEl ? { triggerEl } : {};
    if (typeof openCodeSearch === 'function') {
      openCodeSearch(q, opts);
    } else if (typeof window.ZL_OPEN_CODE_SEARCH === 'function') {
      window.ZL_OPEN_CODE_SEARCH(q, opts);
    } else if (typeof window.ZL_CODE_SEARCH?.open === 'function') {
      window.ZL_CODE_SEARCH.open(q, opts);
    } else {
      SC.toast?.('Code search is not available in this view.');
    }
  }

  const CONNECTIONS_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="5" cy="12" r="2.5"/><circle cx="19" cy="6" r="2.5"/><circle cx="19" cy="18" r="2.5"/><path d="M7.5 11.2 16.5 7"/><path d="M7.5 12.8 16.5 17"/></svg>';

  // Plain-English orientation metadata for every shell view
  const VIEW_META = {
    home: { title: 'Home', purpose: 'Ask questions, search source code & start exploring' },
    metrics: { title: 'Metrics', purpose: 'Codebase health, hotspots & production activity' },
    domains: { title: 'Domains', purpose: 'Business areas & modernization slice planner' },
    programs: { title: 'Programs', purpose: 'Browse COBOL, JCL, PL/I, HLASM & definitions' },
    resources: { title: 'Resources', purpose: 'Inspect VSAM datasets, DB2 tables, IMS & CICS stores' },
    lineage: { title: 'Data Lineage', purpose: 'Trace dataset & DB2/IMS data flow' },
    crud: { title: 'CRUD Matrix', purpose: 'See which programs & jobs read or modify each store' },
    impact: { title: 'Impact', purpose: 'Blast radius of changing a file or store' },
    connections: { title: 'Connections', purpose: 'Find paths & explore 2-hop neighborhoods' },
    screens: { title: 'Screens', purpose: '3270 BMS & IMS MFS screen layouts and journeys' },
    transaction: { title: 'Transactions', purpose: 'Online CICS & IMS transaction entry points' },
    batch: { title: 'Batch', purpose: 'JCL batch job flows, chains & step execution' },
    mock: { title: 'Unit Tests', purpose: 'COBOL unit tests with mocked boundaries' },
    status: { title: 'Status & Options', purpose: 'Live scan status, refresh & auto-watch' },
    map: { title: 'Full Map', purpose: 'Interactive architecture & flow canvas' },
  };

  // ---------- Build Sidebar, Global Top Bar & Shell Main ----------
  const SIDEBAR_KEY = 'zl-sidebar-collapsed';
  let userCollapsed = false;
  try { userCollapsed = localStorage.getItem(SIDEBAR_KEY) === '1'; } catch { /* ignore */ }
  const narrowMq = window.matchMedia('(max-width: 1024px)');
  const collapsed = userCollapsed || narrowMq.matches;
  document.body.classList.add('zl-has-sidebar');
  if (collapsed) document.documentElement.classList.add('zl-side-collapsed');

  const logoSrc = document.querySelector('.brand .mark')?.getAttribute('src') || '';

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
      <button type="button" class="zl-side-search" id="zl-side-search-btn" title="Quick search (Ctrl+K)" aria-label="Quick search (Ctrl+K)">
        ${ICONS.search}
        <span class="zl-nav-label">Quick jump…</span>
        <span class="zl-side-kbd">Ctrl+K</span>
      </button>
      <button type="button" class="zl-side-search zl-side-code-search" id="zl-side-code-search-btn" title="Search code (Ctrl+Shift+F)" aria-label="Search code (Ctrl+Shift+F)">
        ${ICONS.code}
        <span class="zl-nav-label">Search code</span>
        <span class="zl-side-kbd">Ctrl+Shift+F</span>
      </button>
      <div class="zl-nav-wrap" id="zl-nav-wrap">
        <nav class="zl-nav" aria-label="Primary Navigation">
          <div class="zl-nav-section" role="presentation">Overview</div>
          <button type="button" class="zl-nav-item" data-view="metrics" title="Metrics">
            <span class="zl-nav-ico">${ICONS.monitoring}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Metrics</span><span class="zl-nav-sub">Lint &amp; graph health</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="domains" title="Domains">
            <span class="zl-nav-ico">${ICONS.domain}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Domains</span><span class="zl-nav-sub">Business areas</span></span>
          </button>
          <div class="zl-nav-section" role="presentation">Code &amp; Data</div>
          <button type="button" class="zl-nav-item" data-view="programs" title="Programs">
            <span class="zl-nav-ico">${ICONS.terminal}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Programs</span><span class="zl-nav-sub">COBOL, JCL, Copybooks</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="resources" title="Resources">
            <span class="zl-nav-ico">${ICONS.folder_open}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Resources</span><span class="zl-nav-sub">IMS, DB2, DATA</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="lineage" title="Data Lineage">
            <span class="zl-nav-ico">${ICONS.lineage}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Data Lineage</span><span class="zl-nav-sub">Dataset &amp; DB flow</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="crud" title="CRUD Matrix">
            <span class="zl-nav-ico">${ICONS.table_grid}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">CRUD Matrix</span><span class="zl-nav-sub">Who changes which data</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="impact" title="Impact of a change">
            <span class="zl-nav-ico">${ICONS.impact}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Impact</span><span class="zl-nav-sub">What a change reaches</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="connections" title="Connections">
            <span class="zl-nav-ico">${CONNECTIONS_ICON}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Connections</span><span class="zl-nav-sub">Path finder &amp; 2-hop graph</span></span>
          </button>
          <div class="zl-nav-section" role="presentation">Flows &amp; Runtime</div>
          <button type="button" class="zl-nav-item" data-view="screens" title="Screens">
            <span class="zl-nav-ico">${ICONS.screens}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Screens</span><span class="zl-nav-sub">BMS maps &amp; UI</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="transaction" title="Transactions">
            <span class="zl-nav-ico">${ICONS.swap_horiz}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Transactions</span><span class="zl-nav-sub">CICS, IMS entry</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="batch" title="Batch">
            <span class="zl-nav-ico">${ICONS.layers}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Batch</span><span class="zl-nav-sub">JCL flows</span></span>
          </button>
          <div class="zl-nav-section" role="presentation">Workspace</div>
          <button type="button" class="zl-nav-item" data-view="status" title="Status &amp; Options">
            <span class="zl-nav-ico">${ICONS.refresh}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Status &amp; Options <span class="zl-status-dot" id="zl-side-status-dot" aria-hidden="true"></span></span><span class="zl-nav-sub">Refresh &amp; auto-watch</span></span>
          </button>
        </nav>
      </div>
    </div>
    <div class="zl-side-footer">
      ${!SC.exported ? `<button type="button" class="zl-side-map-btn" id="zl-export-btn" title="Export shareable HTML">
        <span class="zl-map-ico">${ICONS.export_ico}</span>
        <span class="zl-nav-label">Export HTML</span>
      </button>` : ''}
      <button type="button" class="zl-side-map-btn" id="zl-map-btn" title="Explore full map">
        <span class="zl-map-ico">${ICONS.map}</span>
        <span class="zl-nav-label">Explore full map</span>
        <span class="zl-map-arrow">${ICONS.arrow_forward}</span>
      </button>
    </div>
  `;

  const topbar = document.createElement('header');
  topbar.id = 'zl-global-topbar';
  topbar.className = 'zl-global-topbar';
  topbar.setAttribute('aria-label', 'Workspace toolbar');
  topbar.innerHTML = `
    <div class="zl-topbar-left">
      <button type="button" class="zl-topbar-icon-btn zl-topbar-sidebar-btn" id="zl-topbar-sidebar-btn" aria-label="Expand navigation sidebar" title="Expand navigation sidebar">
        ${ICONS.sidebar || ICONS.chevron_right}
      </button>
      <button type="button" class="zl-topbar-home-pill" id="zl-topbar-home-btn" title="${hk(projectName)} — Home">
        ${ICONS.home || ''}
        <span class="zl-topbar-home-name">${h(projectName)}</span>
      </button>
      <span class="zl-topbar-sep" id="zl-topbar-crumb-sep" aria-hidden="true">${ICONS.chevron_right}</span>
      <div class="zl-topbar-view-pill" id="zl-topbar-view-pill">
        <span class="zl-topbar-view-title" id="zl-topbar-view-title">Home</span>
        <span class="zl-topbar-view-dot" id="zl-topbar-view-dot" aria-hidden="true">·</span>
        <span class="zl-topbar-view-purpose" id="zl-topbar-view-purpose">Ask questions, search source code &amp; start exploring</span>
      </div>
    </div>
    <div class="zl-topbar-center">
      <form class="zl-topbar-search-form" id="zl-topbar-code-search-form" role="search" autocomplete="off">
        <span class="zl-topbar-search-ico" aria-hidden="true">${ICONS.code}</span>
        <input id="zl-topbar-code-search-input" class="zl-topbar-search-input" type="search" placeholder="Search source code across all files… (Ctrl+Shift+F)" aria-label="Search source code" autocomplete="off" spellcheck="false">
        <button type="submit" id="zl-topbar-code-search-btn" class="zl-topbar-search-submit" title="Search source code across all files (Ctrl+Shift+F)" aria-label="Open source code search (Ctrl+Shift+F)">
          ${ICONS.search}
          <span class="zl-topbar-kbd">Ctrl+Shift+F</span>
        </button>
      </form>
      <button type="button" id="zl-topbar-jump-btn" class="zl-topbar-jump-btn" title="Quick jump to any domain, program, resource, screen, or job (Ctrl+K)" aria-label="Quick jump to component (Ctrl+K)">
        <span>Quick Jump</span>
        <span class="zl-topbar-kbd">Ctrl+K</span>
      </button>
    </div>
    <div class="zl-topbar-right">
      <button type="button" id="zl-topbar-map-btn" class="zl-topbar-action-btn" title="Explore interactive Full Map" aria-label="Open Full Map">
        ${ICONS.map}
        <span class="zl-topbar-btn-txt">Full Map</span>
      </button>
      <div class="zl-topbar-help-wrap">
        <button type="button" id="zl-help-btn" class="zl-topbar-help-btn" aria-label="Help and keyboard shortcuts" aria-haspopup="dialog" aria-expanded="false" aria-controls="zl-help-popover" title="Workspace guide &amp; keyboard shortcuts">
          ${ICONS.help || '?'}
          <span class="zl-topbar-btn-txt">Guide</span>
        </button>
        <div id="zl-help-popover" class="zl-help-popover" role="dialog" aria-modal="false" aria-label="Workspace guide and keyboard shortcuts" hidden>
          <div class="zl-help-hdr">
            <div class="zl-help-hdr-title">
              ${ICONS.sparkles || ''}
              <strong>Workspace &amp; Shortcuts Guide</strong>
            </div>
            <button type="button" id="zl-help-close-btn" class="zl-help-close" aria-label="Close guide" title="Close (Esc)">×</button>
          </div>
          <div class="zl-help-list">
            <div class="zl-help-item">
              <div class="zl-help-item-top">
                <span class="zl-help-item-title">${ICONS.code} Search Code Anytime</span>
                <span class="zl-topbar-kbd">Ctrl+Shift+F</span>
              </div>
              <p>Use the top bar or press <kbd>Ctrl+Shift+F</kbd> on any screen to search across COBOL, JCL, PL/I, HLASM, SQL, BMS/MFS &amp; definitions.</p>
              <button type="button" class="zl-help-try-btn" id="zl-help-try-code-search">Search source code →</button>
            </div>
            <div class="zl-help-item">
              <div class="zl-help-item-top">
                <span class="zl-help-item-title">${ICONS.search} Quick Jump to Any Component</span>
                <span class="zl-topbar-kbd">Ctrl+K</span>
              </div>
              <p>Jump directly to any domain, program, dataset, DB2 table, screen, transaction, or batch job (<kbd>/</kbd> filters the current view).</p>
              <button type="button" class="zl-help-try-btn" id="zl-help-try-jump">Open Quick Jump →</button>
            </div>
            <div class="zl-help-item">
              <div class="zl-help-item-top">
                <span class="zl-help-item-title">${ICONS.terminal} Source Code Hover Inspection</span>
                <span class="zl-help-pill">All languages</span>
              </div>
              <p>Hover identifiers across COBOL, JCL, PL/I, HLASM, SQL, BMS/MFS, IMS &amp; CSD inside the Code Viewer to inspect types, byte sizes, dispositions &amp; callers.</p>
            </div>
            <div class="zl-help-item">
              <div class="zl-help-item-top">
                <span class="zl-help-item-title">${CONNECTIONS_ICON} Connections &amp; Path Finder</span>
                <span class="zl-help-pill">Paths · 2-hop Graph</span>
              </div>
              <p>Use <strong>Connections</strong> to find the shortest path between any two programs, jobs, transactions, or data stores, and explore interactive 1–2 hop neighborhoods.</p>
              <button type="button" class="zl-help-try-btn" id="zl-help-try-connections">Open Connections →</button>
            </div>
            <div class="zl-help-item">
              <div class="zl-help-item-top">
                <span class="zl-help-item-title">${ICONS.lineage} Architecture &amp; Impact</span>
                <span class="zl-help-pill">Lineage · CRUD · Map</span>
              </div>
              <p>Trace end-to-end <strong>Data Lineage</strong>, see data readers/writers in <strong>CRUD Matrix</strong>, check blast radius in <strong>Impact</strong>, or explore the interactive <strong>Full Map</strong>.</p>
            </div>
          </div>
        </div>
      </div>
    </div>
  `;

  const main = document.createElement('main');
  main.id = 'zl-shell-main';
  document.body.appendChild(sidebar);
  document.body.appendChild(topbar);
  document.body.appendChild(main);

  function syncTopbarView(viewName) {
    const key = String(viewName || 'home').toLowerCase();
    const meta = VIEW_META[key] || { title: key.charAt(0).toUpperCase() + key.slice(1), purpose: '' };
    const titleEl = document.getElementById('zl-topbar-view-title');
    const dotEl = document.getElementById('zl-topbar-view-dot');
    const purposeEl = document.getElementById('zl-topbar-view-purpose');
    const homePill = document.getElementById('zl-topbar-home-btn');
    if (titleEl) titleEl.textContent = meta.title;
    if (purposeEl) purposeEl.textContent = meta.purpose;
    if (dotEl) dotEl.hidden = !meta.purpose;
    if (homePill) {
      const onHome = key === 'home';
      homePill.classList.toggle('active', onHome);
      if (onHome) homePill.setAttribute('aria-current', 'page');
      else homePill.removeAttribute('aria-current');
    }
  }

  // ---------- Help & Shortcuts Popover Controller ----------
  const helpBtn = document.getElementById('zl-help-btn');
  const helpPopover = document.getElementById('zl-help-popover');

  function closeHelpPopover(restoreFocus = false) {
    if (!helpPopover || helpPopover.hidden) return;
    helpPopover.hidden = true;
    helpBtn?.setAttribute('aria-expanded', 'false');
    if (restoreFocus && helpBtn?.isConnected) {
      try { helpBtn.focus(); } catch { /* ignore */ }
    }
  }

  function toggleHelpPopover() {
    if (!helpPopover || !helpBtn) return;
    if (!helpPopover.hidden) {
      closeHelpPopover(true);
      return;
    }
    helpPopover.hidden = false;
    helpBtn.setAttribute('aria-expanded', 'true');
    const closeEl = document.getElementById('zl-help-close-btn');
    try { closeEl?.focus(); } catch { /* ignore */ }
  }

  helpBtn?.addEventListener('click', (ev) => {
    ev.preventDefault?.();
    ev.stopPropagation?.();
    toggleHelpPopover();
  });
  document.getElementById('zl-help-close-btn')?.addEventListener('click', () => closeHelpPopover(true));
  document.getElementById('zl-help-try-code-search')?.addEventListener('click', () => {
    closeHelpPopover(false);
    launchCodeSearch('', helpBtn || undefined);
  });
  document.getElementById('zl-help-try-jump')?.addEventListener('click', () => {
    closeHelpPopover(false);
    openCmdPalette();
  });
  document.getElementById('zl-help-try-connections')?.addEventListener('click', () => {
    closeHelpPopover(false);
    S.setView?.('connections');
  });
  helpPopover?.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') {
      ev.preventDefault?.();
      ev.stopPropagation?.();
      closeHelpPopover(true);
    }
  });
  document.addEventListener('click', (ev) => {
    if (!helpPopover || helpPopover.hidden) return;
    const t = ev.target;
    if (helpPopover.contains?.(t) || helpBtn?.contains?.(t)) return;
    closeHelpPopover(false);
  });

  // Show bottom scroll-fade cue whenever .zl-nav overflows vertically
  const navWrapEl = sidebar.querySelector('#zl-nav-wrap');
  const navEl = sidebar.querySelector('.zl-nav');
  function syncNavFade() {
    if (!navWrapEl || !navEl) return;
    const more = navEl.scrollHeight > navEl.clientHeight + 2
      && navEl.scrollTop + navEl.clientHeight < navEl.scrollHeight - 2;
    navWrapEl.classList.toggle('has-more', more);
  }
  if (navEl) {
    navEl.addEventListener('scroll', syncNavFade, { passive: true });
    window.addEventListener('resize', syncNavFade);
    requestAnimationFrame(syncNavFade);
  }

  // ---------- Sidebar Collapse Controller ----------
  const toggleBtn = document.getElementById('zl-sidebar-toggle');
  function applyCollapsed(next, persist) {
    document.documentElement.classList.toggle('zl-side-collapsed', next);
    if (toggleBtn) {
      toggleBtn.innerHTML = next ? ICONS.chevron_right : ICONS.chevron_left;
      toggleBtn.setAttribute('aria-expanded', String(!next));
      toggleBtn.setAttribute('title', next ? 'Expand sidebar' : 'Collapse sidebar');
    }
    if (persist) {
      userCollapsed = next;
      try { localStorage.setItem(SIDEBAR_KEY, next ? '1' : '0'); } catch { /* ignore */ }
    }
    requestAnimationFrame(syncNavFade);
    if (S.getCurrentView?.() === 'map') {
      S.scheduleMapFit?.();
    }
  }
  toggleBtn?.addEventListener('click', () => {
    const next = !document.documentElement.classList.contains('zl-side-collapsed');
    applyCollapsed(next, true);
  });
  document.getElementById('zl-topbar-sidebar-btn')?.addEventListener('click', () => {
    applyCollapsed(false, true);
  });
  narrowMq.addEventListener('change', (ev) => {
    applyCollapsed(ev.matches ? true : userCollapsed, false);
  });

  // ---------- Wire Global Top Bar Controls ----------
  document.getElementById('zl-topbar-home-btn')?.addEventListener('click', () => S.setView?.('home'));
  document.getElementById('zl-topbar-map-btn')?.addEventListener('click', () => S.setView?.('map'));
  document.getElementById('zl-topbar-jump-btn')?.addEventListener('click', () => openCmdPalette());

  const topbarSearchForm = document.getElementById('zl-topbar-code-search-form');
  const topbarSearchInput = document.getElementById('zl-topbar-code-search-input');
  topbarSearchForm?.addEventListener('submit', (ev) => {
    ev.preventDefault?.();
    const val = topbarSearchInput ? topbarSearchInput.value.trim() : '';
    if (topbarSearchInput) {
      topbarSearchInput.value = '';
      topbarSearchInput.blur?.();
    }
    launchCodeSearch(val, topbarSearchInput || undefined);
  });
  topbarSearchInput?.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') {
      ev.preventDefault?.();
      ev.stopPropagation?.();
      topbarSearchInput.value = '';
      topbarSearchInput.blur?.();
    }
  });

  // ---------- Global Shell Command Palette (Ctrl/Cmd+K) ----------
  const cmdPal = document.createElement('div');
  cmdPal.id = 'zl-cmd-palette';
  cmdPal.hidden = true;
  cmdPal.innerHTML = `
    <div class="zl-cmd-box" role="dialog" aria-modal="true" aria-label="Quick search">
      <div class="zl-cmd-in">
        ${ICONS.search}
        <input id="zl-cmd-input" type="text" role="combobox" aria-label="Quick search" aria-autocomplete="list" aria-expanded="false" aria-controls="zl-cmd-results" placeholder="Jump to domain, program, resource, transaction, screen, or batch…" autocomplete="off" spellcheck="false">
      </div>
      <div class="zl-cmd-results" id="zl-cmd-results" role="listbox" aria-label="Search results"></div>
      <div class="zl-cmd-foot">
        <span id="zl-cmd-foot-hint">${hasCodeViewer() ? '↑↓ navigate · ↵ open · ⇧↵ source · Ctrl+Shift+F code search · esc close' : '↑↓ navigate · ↵ open · Ctrl+Shift+F code search · esc close'}</span>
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

  function getCmdIndex() {
    if (!cmdIndexCache) {
      cmdIndexCache = [
        ...nodes.filter((n) => n.id?.startsWith('area.')).map((n) => ({
          kind: 'Domain',
          label: String(n.label || n.id || ''),
          sub: String(n.summary || ''),
          run: () => openInMap('n:' + n.id),
        })),
        ...files.map((f) => ({
          kind: String(formatLangLabel(f.l || f.kind || 'File') || 'File'),
          label: String(f.name || (f.p || '').split('/').pop() || ''),
          sub: String(f.p || ''),
          codePath: f.p,
          run: () => {
            S.setView?.('programs');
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
          return {
            kind: String(it.badge || it.type || 'Resource'),
            label: String(it.name || ''),
            sub: String(it.usage || ''),
            codePath: src?.path || '',
            codeLine: src?.line || 1,
            run: () => {
              S.setView?.('resources');
              S.renderResourceDetail?.(it, S.views.resources);
            },
          };
        }),
        ...routes.map((r) => ({
          kind: 'Transaction',
          label: String(r.p || ''),
          sub: String(r.d || r.f || ''),
          codePath: r.f || '',
          codeLine: r.l || 1,
          run: () => {
            const fid = 'tran.' + r.p;
            if (flowById.has(fid)) playInMap(fid);
            else openInMap('f:' + r.f);
          },
        })),
        ...screens.map((s) => ({
          kind: 'Screen',
          label: String(s.name || s.url || ''),
          sub: String(s.url || s.file || ''),
          codePath: s.file || '',
          run: () => {
            if (s.journey && flowById.has(s.journey)) playInMap(s.journey);
            else openInMap('f:' + s.file);
          },
        })),
        ...getDeduplicatedBatchFlows().map((fl) => ({
          kind: 'Batch',
          label: String((fl.id || '').replace(/^(all\.)?(job|chain)\./, '')),
          sub: String(fl.title || fl.description || ''),
          codePath: fl.about || (fl.steps?.[0]?.ref?.startsWith('f:') ? fl.steps[0].ref.slice(2) : ''),
          run: () => playInMap(fl.id),
        })),
      ];
    }
    return cmdIndexCache;
  }

  let cmdMatches = [];
  let cmdActive = 0;

  function closeCmdPalette(restoreFocus = false) {
    if (cmdPal.hidden) return;
    cmdPal.hidden = true;
    cmdInput.setAttribute('aria-expanded', 'false');
    cmdInput.removeAttribute('aria-activedescendant');
    if (restoreFocus && cmdPrevFocus && cmdPrevFocus.isConnected) {
      try { cmdPrevFocus.focus(); } catch { /* ignore */ }
    }
    cmdPrevFocus = null;
  }

  function renderCmdList() {
    const rawQ = cmdInput.value.trim();
    const q = rawQ.toLowerCase();
    // an exact name first, then names that start with the text, then the rest (stable within each)
    const cmdRank = (x) => {
      const l = String(x.label || '').toLowerCase();
      return l === q ? 0 : l.startsWith(q) ? 1 : l.includes(q) ? 2 : 3;
    };
    const idx = getCmdIndex();
    const cmdFound = q
      ? idx.filter((x) => String(x.label || '').toLowerCase().includes(q)
        || String(x.sub || '').toLowerCase().includes(q)
        || String(x.kind || '').toLowerCase().includes(q))
      : idx;
    const entityMatches = (q
      ? cmdFound.map((x, i) => [cmdRank(x), i, x]).sort((a, b) => a[0] - b[0] || a[1] - b[1]).map((e) => e[2])
      : cmdFound).slice(0, 24);
    const bridgeItem = rawQ
      ? {
          isCodeSearchBridge: true,
          kind: 'Code Search · Ctrl+Shift+F',
          label: `Search all source code for “${rawQ}”`,
          sub: entityMatches.length === 0
            ? 'No component names matched — press Enter to search inside source files'
            : 'Grep inside COBOL, JCL, PL/I, HLASM, SQL & definitions',
          run: () => {
            const prev = cmdPrevFocus;
            closeCmdPalette(false);
            launchCodeSearch(rawQ, prev || undefined);
          },
        }
      : {
          isCodeSearchBridge: true,
          kind: 'Code Search · Ctrl+Shift+F',
          label: 'Search across all source code…',
          sub: 'Find text, symbols, SQL, JCL DSNs & copybooks across every file',
          run: () => {
            const prev = cmdPrevFocus;
            closeCmdPalette(false);
            launchCodeSearch('', prev || undefined);
          },
        };
    cmdMatches = rawQ ? [...entityMatches, bridgeItem] : [bridgeItem, ...entityMatches];
    if (cmdActive >= cmdMatches.length) cmdActive = 0;
    const cvEnabled = hasCodeViewer();
    cmdResults.innerHTML = cmdMatches.map((m, i) => {
      if (m.isCodeSearchBridge) {
        return `<button type="button" id="zl-cmd-opt-${i}" role="option" aria-selected="${i === cmdActive ? 'true' : 'false'}" class="zl-cmd-item zl-cmd-code-bridge ${rawQ ? 'is-bottom' : 'is-top'} ${i === cmdActive ? 'active' : ''}" data-cidx="${i}" data-cmd-code-bridge="1">
          <span class="zl-cmd-bridge-main">${ICONS.code}<span class="zl-trunc"><strong>${h(m.label)}</strong> <span class="zl-cmd-sub">${h(m.sub)}</span></span></span>
          <span class="zl-badge">${h(m.kind)}</span>
        </button>`;
      }
      const btn = `<button type="button" id="zl-cmd-opt-${i}" role="option" aria-selected="${i === cmdActive ? 'true' : 'false'}" class="zl-cmd-item ${i === cmdActive ? 'active' : ''}" data-cidx="${i}">
        <span class="zl-trunc"><strong class="zl-mono">${h(m.label)}</strong> <span class="zl-cmd-sub">${h(m.sub)}</span></span>
        <span class="zl-badge muted">${h(m.kind)}</span>
      </button>`;
      if (!cvEnabled || !m.codePath) return btn;
      return `<div class="zl-cmd-row">${btn}<button type="button" class="zl-inline-code-btn zl-cmd-code-btn" data-cmd-code="${i}" title="View source of ${hk(m.codePath)} (Shift+Enter)" aria-label="View source of ${hk(m.label)}">${ICONS.code}</button></div>`;
    }).join('');
    const activeEl = cmdResults.querySelector('.zl-cmd-item.active');
    if (activeEl) {
      cmdInput.setAttribute('aria-activedescendant', activeEl.id);
      activeEl.scrollIntoView?.({ block: 'nearest' });
    } else {
      cmdInput.removeAttribute('aria-activedescendant');
    }
    cmdResults.querySelectorAll('[data-cidx]').forEach((b) => b.addEventListener('click', () => {
      const item = cmdMatches[+b.dataset.cidx];
      if (!item) return;
      if (item.isCodeSearchBridge) {
        item.run();
        return;
      }
      closeCmdPalette(false);
      item.run();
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

  function openCmdPalette() {
    closeHelpPopover(false);
    cmdPrevFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    if (cmdFootHint) {
      cmdFootHint.textContent = hasCodeViewer()
        ? '↑↓ navigate · ↵ open · ⇧↵ source · Ctrl+Shift+F code search · esc close'
        : '↑↓ navigate · ↵ open · Ctrl+Shift+F code search · esc close';
    }
    cmdPal.hidden = false;
    cmdInput.setAttribute('aria-expanded', 'true');
    cmdInput.value = '';
    cmdActive = 0;
    renderCmdList();
    cmdInput.focus();
  }

  document.getElementById('zl-side-search-btn')?.addEventListener('click', () => openCmdPalette());
  document.getElementById('zl-side-code-search-btn')?.addEventListener('click', (ev) => {
    launchCodeSearch('', ev.currentTarget);
  });
  cmdInput.addEventListener('input', () => { cmdActive = 0; renderCmdList(); });
  cmdInput.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229) return; // an IME is composing: its Enter confirms text
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (cmdMatches.length) { cmdActive = (cmdActive + 1) % cmdMatches.length; renderCmdList(); }
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (cmdMatches.length) { cmdActive = (cmdActive - 1 + cmdMatches.length) % cmdMatches.length; renderCmdList(); }
    } else if (e.key === 'Enter' && cmdMatches[cmdActive]) {
      e.preventDefault();
      const it = cmdMatches[cmdActive];
      if (it.isCodeSearchBridge) {
        it.run();
        return;
      }
      const prev = cmdPrevFocus;
      closeCmdPalette(false);
      if (e.shiftKey && hasCodeViewer() && it.codePath) openCode(it.codePath, { line: it.codeLine || 1, label: it.label, triggerEl: prev || undefined });
      else it.run();
    } else if (e.key === 'Escape') {
      e.preventDefault();
      closeCmdPalette(true);
    }
  });
  cmdPal.addEventListener('click', (e) => { if (e.target === cmdPal) closeCmdPalette(true); });
  cmdPal.addEventListener('keydown', (e) => { e.stopPropagation(); });

  S.sidebar = sidebar;
  S.topbar = topbar;
  S.helpPopover = helpPopover;
  S.main = main;
  S.cmdPal = cmdPal;
  S.cmdInput = cmdInput;
  S.syncTopbarView = syncTopbarView;
  S.closeHelpPopover = closeHelpPopover;
  S.toggleHelpPopover = toggleHelpPopover;
  S.toggleSidebar = () => {
    const next = !document.documentElement.classList.contains('zl-side-collapsed');
    applyCollapsed(next, true);
  };
  S.openCmdPalette = openCmdPalette;
  S.closeCmdPalette = closeCmdPalette;
  S.getCmdIndex = getCmdIndex;
})();
