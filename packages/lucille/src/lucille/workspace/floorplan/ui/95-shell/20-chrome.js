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

  // ---------- Build Sidebar & Shell Main ----------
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
      ${hasCodeViewer() ? `<button type="button" class="zl-side-search zl-side-code-search" id="zl-side-code-search-btn" title="Search code (Ctrl+Shift+F)" aria-label="Search code (Ctrl+Shift+F)">
        ${ICONS.code}
        <span class="zl-nav-label">Search code</span>
        <span class="zl-side-kbd">Ctrl+Shift+F</span>
      </button>` : ''}
      <div class="zl-nav-wrap" id="zl-nav-wrap">
        <nav class="zl-nav" aria-label="Primary Navigation">
          <button type="button" class="zl-nav-item" data-view="metrics" title="Metrics">
            <span class="zl-nav-ico">${ICONS.monitoring}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Metrics</span><span class="zl-nav-sub">Lint &amp; graph health</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="domains" title="Domains">
            <span class="zl-nav-ico">${ICONS.domain}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Domains</span><span class="zl-nav-sub">Business areas</span></span>
          </button>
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

  const main = document.createElement('main');
  main.id = 'zl-shell-main';
  document.body.appendChild(sidebar);
  document.body.appendChild(main);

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
  narrowMq.addEventListener('change', (ev) => {
    applyCollapsed(ev.matches ? true : userCollapsed, false);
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
    const q = cmdInput.value.trim().toLowerCase();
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
    cmdMatches = (q
      ? cmdFound.map((x, i) => [cmdRank(x), i, x]).sort((a, b) => a[0] - b[0] || a[1] - b[1]).map((e) => e[2])
      : cmdFound).slice(0, 24);
    if (cmdActive >= cmdMatches.length) cmdActive = 0;
    const cvEnabled = hasCodeViewer();
    cmdResults.innerHTML = cmdMatches.map((m, i) => {
      const btn = `<button type="button" id="zl-cmd-opt-${i}" role="option" aria-selected="${i === cmdActive ? 'true' : 'false'}" class="zl-cmd-item ${i === cmdActive ? 'active' : ''}" data-cidx="${i}">
        <span class="zl-trunc"><strong class="zl-mono">${h(m.label)}</strong> <span class="zl-cmd-sub">${h(m.sub)}</span></span>
        <span class="zl-badge muted">${h(m.kind)}</span>
      </button>`;
      if (!cvEnabled || !m.codePath) return btn;
      return `<div class="zl-cmd-row">${btn}<button type="button" class="zl-inline-code-btn zl-cmd-code-btn" data-cmd-code="${i}" title="View source of ${hk(m.codePath)} (Shift+Enter)" aria-label="View source of ${hk(m.label)}">${ICONS.code}</button></div>`;
    }).join('') || '<div class="zl-empty" style="padding:24px;">No matching items.</div>';
    const activeEl = cmdResults.querySelector('.zl-cmd-item.active');
    if (activeEl) {
      cmdInput.setAttribute('aria-activedescendant', activeEl.id);
      activeEl.scrollIntoView({ block: 'nearest' });
    } else {
      cmdInput.removeAttribute('aria-activedescendant');
    }
    cmdResults.querySelectorAll('[data-cidx]').forEach((b) => b.addEventListener('click', () => {
      const item = cmdMatches[+b.dataset.cidx];
      closeCmdPalette(false);
      if (item) item.run();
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
    renderCmdList();
    cmdInput.focus();
  }

  document.getElementById('zl-side-search-btn')?.addEventListener('click', () => openCmdPalette());
  document.getElementById('zl-side-code-search-btn')?.addEventListener('click', (ev) => {
    if (!hasCodeViewer()) return;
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
      if (cmdMatches.length) { cmdActive = (cmdActive + 1) % cmdMatches.length; renderCmdList(); }
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (cmdMatches.length) { cmdActive = (cmdActive - 1 + cmdMatches.length) % cmdMatches.length; renderCmdList(); }
    } else if (e.key === 'Enter' && cmdMatches[cmdActive]) {
      e.preventDefault();
      const it = cmdMatches[cmdActive];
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
  S.main = main;
  S.cmdPal = cmdPal;
  S.cmdInput = cmdInput;
  S.openCmdPalette = openCmdPalette;
  S.closeCmdPalette = closeCmdPalette;
  S.getCmdIndex = getCmdIndex;
})();
