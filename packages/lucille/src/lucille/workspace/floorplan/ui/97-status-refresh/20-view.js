// lucille: Status & Options view renderer — KPIs, auto-watch switch,
// per-refresh file change history, focus preservation, and view registration.
(() => {
  'use strict';
  const S = window.ZL_STATUS;
  if (!S) return;
  const { G, h, hk, SERVER, FILE_SET, state } = S;
  const U = window.ZL_UTIL || {};

  const ICON_REFRESH = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/></svg>';

  const formatDuration = typeof U.formatDuration === 'function'
    ? U.formatDuration
    : (ms) => {
      if (typeof ms !== 'number' || Number.isNaN(ms)) return '—';
      if (ms < 1000) return `${ms} ms`;
      return `${(ms / 1000).toFixed(1)} s`;
    };

  const formatTime = typeof U.formatTime === 'function'
    ? U.formatTime
    : (iso) => {
      if (!iso) return 'Never';
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return String(iso);
      try {
        return d.toLocaleString(undefined, {
          month: 'short',
          day: 'numeric',
          hour: '2-digit',
          minute: '2-digit',
          second: '2-digit',
        });
      } catch {
        return iso;
      }
    };

  const formatRelative = typeof U.formatRelative === 'function'
    ? U.formatRelative
    : (iso) => {
      if (!iso) return '';
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return '';
      const secs = Math.max(0, Math.round((Date.now() - d.getTime()) / 1000));
      if (secs < 5) return 'just now';
      if (secs < 60) return `${secs}s ago`;
      const mins = Math.round(secs / 60);
      if (mins < 60) return `${mins}m ago`;
      const hrs = Math.round(mins / 60);
      if (hrs < 24) return `${hrs}h ago`;
      return `${Math.round(hrs / 24)}d ago`;
    };

  const cssEscape = typeof U.cssEscape === 'function'
    ? U.cssEscape
    : (val) => (typeof CSS !== 'undefined' && typeof CSS.escape === 'function'
      ? CSS.escape(String(val ?? ''))
      : String(val ?? '').replace(/["\\]/g, '\\$&'));

  function progressText(progress) {
    if (!progress || !progress.phase) return 'Refreshing…';
    const labels = {
      discover: 'Discovering files',
      read: 'Reading sources',
      extract: 'Scanning sources',
      resolve: 'Resolving links',
      write: 'Writing scan DB',
      build: 'Rebuilding map',
      publish: 'Publishing map',
    };
    const label = labels[progress.phase] || progress.phase;
    if (progress.total > 0) {
      return `${label} (${progress.done}/${progress.total})…`;
    }
    return `${label}…`;
  }

  function hasCodeViewer() {
    if (window.FLOORPLAN_FEATURES && typeof window.FLOORPLAN_FEATURES.codeViewer === 'boolean') {
      return window.FLOORPLAN_FEATURES.codeViewer;
    }
    return typeof window.ZL_OPEN_CODE === 'function';
  }

  const ICON_CODE = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="width:13px;height:13px;"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>';

  function renderFileRows(entry) {
    const files = entry.files || {};
    const rows = [
      ...(files.added || []).map((p) => ({ kind: 'add', label: 'Added', path: p })),
      ...(files.modified || []).map((p) => ({ kind: 'mod', label: 'Modified', path: p })),
      ...(files.deleted || []).map((p) => ({ kind: 'del', label: 'Deleted', path: p })),
    ];
    let html = '';
    if (entry.error) {
      html += `<div class="zl-st-alert err" style="margin-bottom:10px;"><span>${h(entry.error)}</span></div>`;
    }
    if (!rows.length) {
      if (!entry.error) {
        html += '<div class="zl-st-empty" style="padding:10px 4px;">No source files added, modified, or deleted in this refresh.</div>';
      }
    } else {
      const showCode = hasCodeViewer();
      html += `<ul class="zl-st-file-list">${rows.map((r) => {
        const canOpen = r.kind !== 'del' && FILE_SET.has(r.path);
        const codeBtn = (showCode && r.kind !== 'del')
          ? `<button type="button" class="zl-icon-btn" style="width:24px;height:24px;flex-shrink:0;" data-code-file="${hk(r.path)}" data-code-ctx="${hk(`Refresh · ${r.label}`)}" title="View source of ${hk(r.path)}" aria-label="View source of ${hk(r.path)}">${ICON_CODE}</button>`
          : '';
        if (canOpen) {
          if (codeBtn) {
            return `<li class="zl-st-file-row has-btn" style="display:flex;align-items:center;gap:6px;"><button type="button" class="zl-st-file-btn" style="flex:1 1 auto;min-width:0;" data-open-file="${hk(r.path)}" title="Open ${hk(r.path)} on map">
            <span class="zl-st-file-tag ${r.kind}">${r.label}</span>
            <span>${h(r.path)}</span>
          </button>${codeBtn}</li>`;
          }
          return `<li class="zl-st-file-row has-btn"><button type="button" class="zl-st-file-btn" data-open-file="${hk(r.path)}" title="Open ${hk(r.path)} on map">
            <span class="zl-st-file-tag ${r.kind}">${r.label}</span>
            <span>${h(r.path)}</span>
          </button></li>`;
        }
        if (codeBtn) {
          return `<li class="zl-st-file-row" style="display:flex;align-items:center;gap:6px;">
          <span style="display:inline-flex;align-items:center;gap:8px;flex:1 1 auto;min-width:0;"><span class="zl-st-file-tag ${r.kind}">${r.label}</span><span>${h(r.path)}</span></span>
          ${codeBtn}
        </li>`;
        }
        return `<li class="zl-st-file-row">
          <span class="zl-st-file-tag ${r.kind}">${r.label}</span>
          <span>${h(r.path)}</span>
        </li>`;
      }).join('')}</ul>`;
      if (entry.truncated) {
        html += '<p style="margin:8px 0 0;font-size:11.5px;color:var(--frappe-subtext0);">File list capped to the first 500 entries per category.</p>';
      }
    }
    if (Array.isArray(entry.warnings) && entry.warnings.length) {
      html += `<div style="margin-top:10px;font-size:12px;color:var(--warn-text);">
        <strong>Warnings (${entry.warnings.length}):</strong>
        ${entry.warnings.slice(0, 5).map((w) => `<div style="margin-top:3px;">• ${h(w)}</div>`).join('')}
      </div>`;
    }
    return html;
  }

  function renderHistoryEntry(entry) {
    const counts = entry.counts || {};
    // a whole count or 0: these go into markup unescaped
    const num = (v) => (Number.isSafeInteger(v) && v >= 0 ? v : 0);
    const added = num(counts.added);
    const modified = num(counts.modified);
    const deleted = num(counts.deleted);
    const ok = entry.status === 'ok';
    const trig = entry.trigger === 'auto' ? 'auto' : 'manual';
    const isOpen = state.openIds.has(String(entry.id));
    const pills = [];
    if (added) pills.push(`<span class="zl-st-chg-pill add">+${added} added</span>`);
    if (modified) pills.push(`<span class="zl-st-chg-pill mod">~${modified} modified</span>`);
    if (deleted) pills.push(`<span class="zl-st-chg-pill del">-${deleted} deleted</span>`);
    if (!pills.length && ok) pills.push('<span class="zl-st-chg-pill none">No file changes</span>');
    return `
      <details class="zl-st-hist-item" data-hist-id="${hk(String(entry.id))}"${isOpen ? ' open' : ''}>
        <summary>
          <div class="zl-st-hist-left">
            <span class="zl-st-chev" aria-hidden="true">▸</span>
            <span class="zl-st-pill ${ok ? 'ok' : 'err'}">${ok ? 'OK' : 'Error'}</span>
            <span class="zl-st-pill ${trig}">${trig}</span>
            <span class="zl-st-hist-time" title="${hk(entry.finishedAt || entry.startedAt || '')}">${h(formatTime(entry.finishedAt || entry.startedAt))}</span>
            <span class="zl-st-hist-dur">${h(formatDuration(entry.durationMs))}${entry.scanMode ? ` · ${h(entry.scanMode)}` : ''}</span>
          </div>
          <div class="zl-st-hist-right">
            ${pills.join('')}
          </div>
        </summary>
        <div class="zl-st-hist-body">
          ${renderFileRows(entry)}
        </div>
      </details>`;
  }

  function paintStatic(main) {
    const fileCount = (G.files || []).length;
    const exportedAt = G.meta?.exported?.at || '';
    main.innerHTML = `
      <div class="zl-page" id="zl-status-root">
        <header class="zl-page-hdr">
          <div>
            <h1>Status &amp; Options</h1>
            <p>Live refresh and file watching are available when serving the map locally.</p>
          </div>
        </header>
        <div class="zl-st-alert info">
          <span>This is a standalone exported HTML file. Run <code class="zl-mono">lu floorplan serve</code> to trigger live refreshes, enable auto-watch, and inspect refresh history.</span>
        </div>
        <div class="zl-st-kpis">
          <div class="zl-st-kpi">
            <div class="zl-st-kpi-label">Mode</div>
            <div class="zl-st-kpi-val"><span class="zl-st-pill muted">Static HTML</span></div>
            <div class="zl-st-kpi-sub">Read-only snapshot</div>
          </div>
          <div class="zl-st-kpi">
            <div class="zl-st-kpi-label">Indexed Files</div>
            <div class="zl-st-kpi-val">${h(String(fileCount))}</div>
            <div class="zl-st-kpi-sub">${h(G.project?.name || 'Application')}</div>
          </div>
          <div class="zl-st-kpi">
            <div class="zl-st-kpi-label">Exported</div>
            <div class="zl-st-kpi-val" style="font-size:15px;">${h(exportedAt ? formatTime(exportedAt) : 'Built locally')}</div>
            <div class="zl-st-kpi-sub">${h(exportedAt || 'Run lu floorplan build to update')}</div>
          </div>
        </div>
      </div>`;
  }

  // Which control has the keyboard focus inside *main*, as a selector that
  // finds the same control after a repaint.
  function focusKey(main) {
    const el = document.activeElement;
    if (!el || !main.contains(el)) return null;
    if (el.id) return `#${cssEscape(el.id)}`;
    const det = el.closest('details[data-hist-id]');
    const inEntry = det ? `details[data-hist-id="${cssEscape(det.dataset.histId)}"] ` : '';
    if (el.dataset?.openFile !== undefined) {
      return `${inEntry}[data-open-file="${cssEscape(el.dataset.openFile)}"]`;
    }
    if (el.dataset?.codeFile !== undefined) {
      return `${inEntry}[data-code-file="${cssEscape(el.dataset.codeFile)}"]`;
    }
    if (det && el.tagName === 'SUMMARY') {
      return `details[data-hist-id="${cssEscape(det.dataset.histId)}"] > summary`;
    }
    return null;
  }

  function paint(main, api) {
    if (!SERVER) {
      paintStatic(main);
      return;
    }
    const focused = focusKey(main);
    paintLive(main, api);
    if (focused) {
      const again = main.querySelector(focused);
      if (again) again.focus({ preventScroll: true });
    }
  }

  function paintLive(main, api) {
    const st = state.statusData;
    const curState = st ? st.state : 'idle';
    const busy = curState === 'refreshing' || state.requesting;
    const activeProgress = curState === 'refreshing' ? st?.progress : null;
    const autoOn = Boolean(st?.autoRefresh);
    const watcher = st?.watcher || {};
    // the switch shows the setting; the labels show whether files are
    // actually being watched
    const watching = autoOn && Boolean(watcher.active);
    const watchLabel = watching ? 'Watching' : autoOn ? 'Stopped' : 'Off';
    const watchPill = watching ? 'ok' : autoOn ? 'err' : 'muted';
    const activeLabel = watching ? 'Active' : autoOn ? 'Not watching' : 'Disabled';
    const backend = watcher.backend || watcher.available || 'polling';
    const history = Array.isArray(st?.history) ? st.history : [];
    const lastTime = st?.lastRefreshAt || st?.lastBuildAt || null;
    const statePill = busy
      ? '<span class="zl-st-pill busy">Refreshing</span>'
      : curState === 'error'
        ? '<span class="zl-st-pill err">Error</span>'
        : '<span class="zl-st-pill ok">Idle</span>';
    const repoBasename = (p) => {
      if (!p) return '';
      const trimmed = String(p).replace(/[\\/]+$/, '');
      const parts = trimmed.split(/[\\/]/);
      return parts[parts.length - 1] || trimmed;
    };
    const stateSub = busy
      ? progressText(activeProgress)
      : curState === 'error'
        ? 'Last refresh encountered an error'
        : 'Ready for incremental scan';

    main.innerHTML = `
      <div class="zl-page" id="zl-status-root">
        <header class="zl-page-hdr">
          <div>
            <h1>Status &amp; Options</h1>
            <p>Refresh the codebase map without stopping the server, or watch source files automatically.</p>
          </div>
          <div class="zl-st-hdr-actions">
            <button type="button" class="zl-st-btn" id="zl-refresh-now-btn"${busy ? ' aria-disabled="true" aria-busy="true"' : ''}>
              <span class="${busy ? 'zl-st-spin' : ''}" style="display:inline-flex;">${ICON_REFRESH}</span>
              <span>${busy ? h(progressText(activeProgress)) : 'Refresh Now'}</span>
            </button>
          </div>
        </header>

        ${state.uiError ? `<div class="zl-st-alert err" role="alert"><span>${h(state.uiError)}</span></div>` : ''}
        ${state.statusError ? `<div class="zl-st-alert err" role="alert"><span>${h(state.statusError)}</span></div>` : ''}
        ${st?.lastError ? `<div class="zl-st-alert err" role="alert"><span><strong>Last refresh failed:</strong> ${h(st.lastError)}</span></div>` : ''}
        ${watcher.error ? `<div class="zl-st-alert warn" role="status"><span><strong>Watcher note:</strong> ${h(watcher.error)}</span></div>` : ''}

        <section class="zl-st-kpis" aria-label="Server Status Summary">
          <div class="zl-st-kpi">
            <div class="zl-st-kpi-label">Index State</div>
            <div class="zl-st-kpi-val">${statePill}</div>
            <div class="zl-st-kpi-sub" role="status" aria-live="polite" title="${hk(stateSub)}">${h(stateSub)}</div>
          </div>
          <div class="zl-st-kpi">
            <div class="zl-st-kpi-label">Indexed Files</div>
            <div class="zl-st-kpi-val">${h(String(st ? st.fileCount : (G.files || []).length))}</div>
            <div class="zl-st-kpi-sub" title="${hk(st?.repo || '')}">${h(st?.repo ? repoBasename(st.repo) : 'Loading…')}</div>
          </div>
          <div class="zl-st-kpi">
            <div class="zl-st-kpi-label">Last Refresh</div>
            <div class="zl-st-kpi-val" style="font-size:15px;" title="${hk(lastTime || '')}">${h(formatTime(lastTime))}</div>
            <div class="zl-st-kpi-sub">${h(lastTime ? formatRelative(lastTime) : 'No refresh run yet')}</div>
          </div>
          <div class="zl-st-kpi">
            <div class="zl-st-kpi-label">Auto-Refresh</div>
            <div class="zl-st-kpi-val">
              <span class="zl-st-pill ${watchPill}">${watchLabel}</span>
            </div>
            <div class="zl-st-kpi-sub">Backend: ${h(backend)}</div>
          </div>
        </section>

        <section class="zl-st-card" aria-label="Refresh Options">
          <div class="zl-st-card-hdr">
            <h2>Refresh Options</h2>
            <span class="zl-st-pill muted">Watcher: ${h(backend)}</span>
          </div>
          <div class="zl-st-opt-row">
            <div>
              <div class="zl-st-opt-title">Auto-refresh on file changes</div>
              <div class="zl-st-opt-desc">
                Automatically run an incremental scan and rebuild the map whenever source files change in the repository.
                Uses native OS watching (<code class="zl-mono">inotify</code> on Linux, <code class="zl-mono">ReadDirectoryChangesW</code> on Windows) with automatic polling fallback and debouncing for rapid save bursts.
              </div>
              <div class="zl-st-opt-meta">
                <span class="zl-st-pill ${watchPill}">${activeLabel}</span>
                <span class="zl-st-pill muted">Debounce: ${h(String(watcher.debounceMs || 500))} ms</span>
              </div>
            </div>
            <button
              type="button"
              role="switch"
              id="zl-autorefresh-toggle"
              class="zl-st-switch"
              aria-checked="${autoOn ? 'true' : 'false'}"
              aria-label="Toggle auto-refresh on file changes"
              ${!st ? 'disabled' : ''}
              ${state.toggling ? 'aria-busy="true"' : ''}
            ></button>
          </div>
          <dl class="zl-st-kv">
            <dt>Repository</dt>
            <dd>${h(st?.repo || '—')}</dd>
            <dt>Map folder</dt>
            <dd>${h(st?.out || '—')}</dd>
            <dt>Scan database</dt>
            <dd>${h(st?.db || st?.dbError || '—')}</dd>
          </dl>
        </section>

        <section class="zl-st-card" aria-label="Refresh History">
          <div class="zl-st-card-hdr">
            <h2>Recent Refreshes</h2>
            <span class="zl-st-pill muted">Last ${h(String(history.length))} of 5</span>
          </div>
          ${history.length
            ? `<div class="zl-st-hist-list">${history.map(renderHistoryEntry).join('')}</div>`
            : '<div class="zl-st-empty">No refreshes recorded yet. Click <strong>Refresh Now</strong> or enable <strong>Auto-refresh</strong> to see file updates here.</div>'}
        </section>
      </div>`;

    const refreshBtn = main.querySelector('#zl-refresh-now-btn');
    if (refreshBtn) {
      // stays focusable while busy (aria-disabled, not disabled), so the
      // keyboard focus survives the repaints a refresh makes
      refreshBtn.addEventListener('click', () => {
        if (refreshBtn.getAttribute('aria-disabled') !== 'true') S.triggerRefresh();
      });
    }
    const autoBtn = main.querySelector('#zl-autorefresh-toggle');
    if (autoBtn) {
      autoBtn.addEventListener('click', () => { S.toggleAutoRefresh(!autoOn); });
    }
    main.querySelectorAll('details[data-hist-id]').forEach((det) => {
      det.addEventListener('toggle', () => {
        const id = String(det.dataset.histId || '');
        if (det.open) state.openIds.add(id);
        else state.openIds.delete(id);
      });
    });
    main.querySelectorAll('[data-open-file]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const path = btn.dataset.openFile;
        if (path && api?.openInMap) api.openInMap('f:' + path);
      });
    });
    if (hasCodeViewer()) {
      main.querySelectorAll('[data-code-file]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.preventDefault();
          ev.stopPropagation();
          const path = btn.dataset.codeFile;
          const openCode = api?.openCode || window.ZL_OPEN_CODE;
          if (path && openCode) openCode(path, { context: btn.dataset.codeCtx || 'Recent refresh', triggerEl: btn });
        });
      });
    }
  }

  function renderStatus(main, api) {
    state.activeMain = main;
    state.activeApi = api;
    paint(main, api);
    if (SERVER) S.loadStatus();
  }

  S.paint = paint;
  window.ZL_EXTRA_VIEWS = Object.assign(window.ZL_EXTRA_VIEWS || {}, {
    status: renderStatus,
  });

  if (SERVER) S.loadStatus();
  if (typeof location !== 'undefined' && /(?:^#|[?&])view=status(?:&|$)/.test(location.hash || '')) {
    window.ZL_SHOW_VIEW?.('status', { force: true, fromHash: true, preserveCode: true });
  }
})();
