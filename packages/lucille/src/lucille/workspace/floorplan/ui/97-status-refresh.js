// lucille: Status & Options view — live map refresh, native OS auto-watch,
// and history of the last 5 refreshes with per-refresh file change details.
(() => {
  const SC = window.Floorplan;
  if (!SC) return;
  const G = SC.graph || {};
  const { h, hk } = SC;
  const SERVER = window.FLOORPLAN_SERVER || null;
  const FILE_SET = new Set((G.files || []).map((f) => f.p));

  // ---------- Scoped Styles ----------
  const style = document.createElement('style');
  style.textContent = `
.zl-status-dot {
  display: inline-block;
  width: 7px;
  height: 7px;
  border-radius: 999px;
  margin-left: 6px;
  vertical-align: middle;
  opacity: 0;
  transition: opacity 150ms ease, background 150ms ease;
}
.zl-status-dot.watching { opacity: 1; background: var(--frappe-green); }
.zl-status-dot.refreshing { opacity: 1; background: var(--frappe-lavender); animation: zl-st-pulse 1.1s ease-in-out infinite; }
.zl-status-dot.error { opacity: 1; background: var(--frappe-red); }
@keyframes zl-st-pulse {
  0%, 100% { opacity: 1; transform: scale(1); }
  50% { opacity: 0.35; transform: scale(0.85); }
}
@keyframes zl-st-spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
.zl-st-spin { animation: zl-st-spin 0.9s linear infinite; }
.zl-st-hdr-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.zl-st-btn {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 9px 16px;
  border-radius: 8px;
  border: 1px solid transparent;
  background: var(--frappe-lavender);
  color: var(--on-text);
  font-family: var(--sans);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: background 150ms ease, opacity 150ms ease;
}
.zl-st-btn:hover:not(:disabled) { background: var(--accent-hover); }
.zl-st-btn:disabled, .zl-st-btn[aria-disabled="true"] { opacity: 0.6; cursor: not-allowed; }
.zl-st-btn svg { width: 15px; height: 15px; flex-shrink: 0; }
.zl-st-kpis {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 14px;
  margin-bottom: 20px;
}
.zl-st-kpi {
  background: var(--frappe-mantle);
  border: 1px solid var(--hair);
  border-radius: 10px;
  padding: 16px 18px;
}
.zl-st-kpi-label {
  font-size: 11px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--frappe-subtext0);
  margin-bottom: 8px;
}
.zl-st-kpi-val {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 19px;
  font-weight: 700;
  color: var(--frappe-text);
  line-height: 1.2;
}
.zl-st-kpi-sub {
  margin-top: 6px;
  font-size: 12px;
  color: var(--frappe-subtext0);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.zl-st-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
  letter-spacing: 0.02em;
  border: 1px solid transparent;
}
.zl-st-pill.ok { background: var(--ok-bg); color: var(--frappe-green); border-color: rgba(166, 209, 137, 0.28); }
.zl-st-pill.busy { background: rgba(186, 187, 241, 0.14); color: var(--frappe-lavender); border-color: rgba(186, 187, 241, 0.3); }
.zl-st-pill.err { background: rgba(231, 130, 132, 0.14); color: var(--frappe-red); border-color: rgba(231, 130, 132, 0.3); }
.zl-st-pill.muted { background: var(--frappe-surface0); color: var(--frappe-subtext1); border-color: var(--hair); }
.zl-st-pill.auto { background: rgba(140, 170, 238, 0.14); color: var(--frappe-blue); border-color: rgba(140, 170, 238, 0.28); }
.zl-st-pill.manual { background: rgba(202, 158, 230, 0.14); color: var(--frappe-mauve); border-color: rgba(202, 158, 230, 0.28); }
.zl-st-card {
  background: var(--frappe-mantle);
  border: 1px solid var(--hair);
  border-radius: 10px;
  padding: 18px 20px;
  margin-bottom: 20px;
}
.zl-st-card-hdr {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
}
.zl-st-card-hdr h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--frappe-text);
}
.zl-st-opt-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 18px;
  padding: 12px 0;
  border-bottom: 1px solid var(--hair);
}
.zl-st-opt-row:first-of-type { padding-top: 2px; }
.zl-st-opt-row:last-of-type { border-bottom: 0; padding-bottom: 2px; }
.zl-st-opt-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--frappe-text);
  margin-bottom: 4px;
}
.zl-st-opt-desc {
  font-size: 12.5px;
  color: var(--frappe-subtext0);
  line-height: 1.45;
  max-width: 680px;
}
.zl-st-opt-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 8px;
}
.zl-st-switch {
  position: relative;
  width: 44px;
  height: 24px;
  border-radius: 999px;
  border: 1px solid var(--hair-2);
  background: var(--frappe-surface0);
  cursor: pointer;
  flex-shrink: 0;
  padding: 0;
  transition: background 160ms ease, border-color 160ms ease;
}
.zl-st-switch[aria-checked="true"] {
  background: var(--frappe-green);
  border-color: var(--frappe-green);
}
.zl-st-switch:disabled { opacity: 0.55; cursor: not-allowed; }
.zl-st-switch::after {
  content: '';
  position: absolute;
  top: 2px;
  left: 2px;
  width: 18px;
  height: 18px;
  border-radius: 999px;
  background: var(--frappe-text);
  transition: transform 160ms ease, background 160ms ease;
}
.zl-st-switch[aria-checked="true"]::after {
  transform: translateX(20px);
  background: var(--on-text);
}
.zl-st-kv {
  display: grid;
  grid-template-columns: 140px 1fr;
  gap: 8px 14px;
  font-size: 12.5px;
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--hair);
}
.zl-st-kv dt {
  color: var(--frappe-subtext0);
  font-weight: 500;
}
.zl-st-kv dd {
  margin: 0;
  color: var(--frappe-subtext1);
  font-family: var(--mono);
  font-size: 12px;
  overflow-wrap: anywhere;
}
.zl-st-alert {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  border-radius: 9px;
  margin-bottom: 18px;
  font-size: 13px;
  line-height: 1.45;
}
.zl-st-alert.err {
  background: rgba(231, 130, 132, 0.12);
  border: 1px solid rgba(231, 130, 132, 0.35);
  color: var(--frappe-red);
}
.zl-st-alert.warn {
  background: var(--warn-bg);
  border: 1px solid rgba(239, 159, 118, 0.32);
  color: var(--warn-text);
}
.zl-st-alert.info {
  background: rgba(140, 170, 238, 0.11);
  border: 1px solid rgba(140, 170, 238, 0.3);
  color: var(--frappe-subtext1);
}
.zl-st-hist-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.zl-st-hist-item {
  border: 1px solid var(--hair);
  border-radius: 9px;
  background: var(--frappe-base);
  overflow: hidden;
}
.zl-st-hist-item summary {
  list-style: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 14px;
  cursor: pointer;
  user-select: none;
  flex-wrap: wrap;
}
.zl-st-hist-item summary::-webkit-details-marker { display: none; }
.zl-st-hist-item summary:hover { background: var(--surface-hover); }
.zl-st-hist-item summary:focus-visible { outline: 2px solid var(--frappe-lavender); outline-offset: -2px; background: var(--surface-hover); }
.zl-st-hist-left, .zl-st-hist-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.zl-st-hist-time {
  font-size: 13px;
  font-weight: 500;
  color: var(--frappe-text);
}
.zl-st-hist-dur {
  font-family: var(--mono);
  font-size: 11.5px;
  color: var(--frappe-subtext0);
}
.zl-st-chg-pill {
  font-family: var(--mono);
  font-size: 11px;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: 5px;
}
.zl-st-chg-pill.add { background: rgba(166, 209, 137, 0.14); color: var(--frappe-green); }
.zl-st-chg-pill.mod { background: rgba(239, 159, 118, 0.14); color: var(--frappe-peach); }
.zl-st-chg-pill.del { background: rgba(231, 130, 132, 0.14); color: var(--frappe-red); }
.zl-st-chg-pill.none { background: var(--frappe-surface0); color: var(--frappe-subtext0); }
.zl-st-hist-body {
  border-top: 1px solid var(--hair);
  padding: 12px 14px;
  background: var(--frappe-mantle);
}
.zl-st-file-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 5px;
  max-height: 260px;
  overflow-y: auto;
}
.zl-st-file-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-family: var(--mono);
  font-size: 12px;
  color: var(--frappe-subtext1);
  padding: 4px 6px;
  border-radius: 5px;
}
.zl-st-file-row.has-btn { padding: 0; }
.zl-st-file-btn {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 4px 6px;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.zl-st-file-btn:hover { background: var(--frappe-surface0); color: var(--frappe-text); }
.zl-st-file-btn:focus-visible { outline: 2px solid var(--frappe-lavender); outline-offset: -2px; background: var(--frappe-surface0); color: var(--frappe-text); }
.zl-st-file-tag {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 64px;
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 10.5px;
  font-weight: 700;
  text-transform: uppercase;
  flex-shrink: 0;
}
.zl-st-file-tag.add { background: rgba(166, 209, 137, 0.16); color: var(--frappe-green); }
.zl-st-file-tag.mod { background: rgba(239, 159, 118, 0.16); color: var(--frappe-peach); }
.zl-st-file-tag.del { background: rgba(231, 130, 132, 0.16); color: var(--frappe-red); }
.zl-st-chev {
  color: var(--frappe-subtext0);
  font-size: 11px;
  transition: transform 140ms ease;
}
.zl-st-hist-item[open] .zl-st-chev { transform: rotate(90deg); }
.zl-st-empty {
  padding: 20px 12px;
  text-align: center;
  color: var(--frappe-subtext0);
  font-size: 13px;
}
@media (max-width: 640px) {
  .zl-st-kv { grid-template-columns: 1fr; gap: 4px; }
}
`;
  document.head.appendChild(style);

  const ICON_REFRESH = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/></svg>';

  // ---------- Client State ----------
  let statusData = null;
  // A refresh or toggle command's error stays until the next command; a
  // failed status load is kept apart and clears once a valid snapshot
  // arrives (a live event or a later load).
  let uiError = null;
  let statusError = null;
  // Snapshots applied so far: a status GET that fails after a newer
  // snapshot arrived is not shown as an error.
  let applied = 0;
  let toggling = false;
  let requesting = false;
  let activeMain = null;
  let activeApi = null;
  // The newest status revision applied: an older snapshot (a slow GET that
  // finishes after a newer event) is dropped.
  let lastRevision = -1;
  const openIds = new Set();
  let seededOpen = false;

  async function apiFetch(path, opts = {}) {
    if (!SERVER) throw new Error('Live server not available');
    const headers = { 'X-Floorplan-Token': SERVER.token };
    if (opts.body !== undefined) headers['Content-Type'] = 'application/json';
    const res = await fetch(path, {
      method: opts.method || 'GET',
      headers,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      cache: 'no-store',
    });
    const text = await res.text();
    let payload = {};
    try { payload = text ? JSON.parse(text) : {}; } catch { payload = { error: text }; }
    if (!res.ok) {
      throw new Error(payload.error || `Request failed (${res.status})`);
    }
    return payload;
  }

  function formatDuration(ms) {
    if (typeof ms !== 'number' || Number.isNaN(ms)) return '—';
    if (ms < 1000) return `${ms} ms`;
    return `${(ms / 1000).toFixed(1)} s`;
  }

  function formatTime(iso) {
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
  }

  function formatRelative(iso) {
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
  }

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

  function updateSidebarDot() {
    const dot = document.getElementById('zl-side-status-dot');
    if (!dot || !statusData) return;
    dot.classList.remove('watching', 'refreshing', 'error');
    if (statusData.state === 'refreshing') {
      dot.classList.add('refreshing');
      dot.title = 'Refreshing map…';
    } else if (statusData.state === 'error') {
      dot.classList.add('error');
      dot.title = 'Last refresh failed';
    } else if (statusData.autoRefresh && statusData.watcher?.active) {
      dot.classList.add('watching');
      dot.title = `Auto-refresh active (${statusData.watcher?.backend || 'watcher'})`;
    } else if (statusData.autoRefresh) {
      dot.classList.add('error');
      dot.title = 'Auto-refresh is on but the watcher stopped';
    } else {
      dot.title = '';
    }
  }

  function onStatusView() {
    return Boolean(activeMain && activeMain.querySelector('#zl-status-root'));
  }

  function applyStatus(next) {
    if (!next || typeof next !== 'object') return;
    if (typeof next.revision === 'number') {
      if (next.revision < lastRevision) return;
      if (next.revision === lastRevision) {
        if (!statusError) return;
        statusError = null;
        applied += 1;
        if (onStatusView()) paint(activeMain, activeApi);
        return;
      }
      lastRevision = next.revision;
    }
    statusData = next;
    applied += 1;
    statusError = null;
    if (!seededOpen && Array.isArray(next.history) && next.history.length) {
      seededOpen = true;
      const first = next.history[0];
      if ((first.counts?.total || 0) > 0 || first.status === 'error') {
        openIds.add(String(first.id));
      }
    }
    updateSidebarDot();
    if (activeMain && activeMain.querySelector('#zl-status-root')) {
      paint(activeMain, activeApi);
    }
  }

  async function loadStatus() {
    if (!SERVER) return;
    const seen = applied;
    try {
      const data = await apiFetch('/api/refresh/status');
      applyStatus(data);
    } catch (err) {
      // a newer snapshot came while this GET ran: the view is current
      if (applied !== seen) return;
      statusError = err.message || 'Could not load refresh status';
      if (activeMain && activeMain.querySelector('#zl-status-root')) {
        paint(activeMain, activeApi);
      }
    }
  }

  async function triggerRefresh() {
    // set before the first await: a second press before any status arrives
    // must not send a second request
    if (!SERVER || requesting) return;
    requesting = true;
    uiError = null;
    if (onStatusView()) paint(activeMain, activeApi);
    try {
      const res = await apiFetch('/api/refresh', { method: 'POST', body: {} });
      if (res.status) applyStatus(res.status);
    } catch (err) {
      uiError = err.message || 'Refresh request failed';
      // the user may have moved to another view meanwhile: keep the error
      // for when they come back
    } finally {
      requesting = false;
      if (onStatusView()) paint(activeMain, activeApi);
    }
  }

  async function toggleAutoRefresh(enabled) {
    if (!SERVER || toggling) return;
    toggling = true;
    uiError = null;
    if (onStatusView()) paint(activeMain, activeApi);
    try {
      const res = await apiFetch('/api/refresh/auto', {
        method: 'POST',
        body: { enabled },
      });
      if (res.status) applyStatus(res.status);
    } catch (err) {
      uiError = err.message || 'Could not update auto-refresh setting';
    } finally {
      toggling = false;
      if (activeMain && activeMain.querySelector('#zl-status-root')) {
        paint(activeMain, activeApi);
      }
    }
  }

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
      html += `<ul class="zl-st-file-list">${rows.map((r) => {
        const canOpen = r.kind !== 'del' && FILE_SET.has(r.path);
        if (canOpen) {
          return `<li class="zl-st-file-row has-btn"><button type="button" class="zl-st-file-btn" data-open-file="${hk(r.path)}" title="Open ${hk(r.path)} on map">
            <span class="zl-st-file-tag ${r.kind}">${r.label}</span>
            <span>${h(r.path)}</span>
          </button></li>`;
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
    const total = num(counts.total);
    const ok = entry.status === 'ok';
    const trig = entry.trigger === 'auto' ? 'auto' : 'manual';
    const isOpen = openIds.has(String(entry.id));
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
    if (el.id) return `#${CSS.escape(el.id)}`;
    const det = el.closest('details[data-hist-id]');
    const inEntry = det ? `details[data-hist-id="${CSS.escape(det.dataset.histId)}"] ` : '';
    if (el.dataset?.openFile !== undefined) {
      return `${inEntry}[data-open-file="${CSS.escape(el.dataset.openFile)}"]`;
    }
    if (det && el.tagName === 'SUMMARY') {
      return `details[data-hist-id="${CSS.escape(det.dataset.histId)}"] > summary`;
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
    const st = statusData;
    const state = st ? st.state : 'idle';
    const busy = state === 'refreshing' || requesting;
    const activeProgress = state === 'refreshing' ? st?.progress : null;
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
      : state === 'error'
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
      : state === 'error'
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

        ${uiError ? `<div class="zl-st-alert err" role="alert"><span>${h(uiError)}</span></div>` : ''}
        ${statusError ? `<div class="zl-st-alert err" role="alert"><span>${h(statusError)}</span></div>` : ''}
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
              ${toggling ? 'aria-busy="true"' : ''}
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
        if (refreshBtn.getAttribute('aria-disabled') !== 'true') triggerRefresh();
      });
    }
    const autoBtn = main.querySelector('#zl-autorefresh-toggle');
    if (autoBtn) {
      autoBtn.addEventListener('click', () => { toggleAutoRefresh(!autoOn); });
    }
    main.querySelectorAll('details[data-hist-id]').forEach((det) => {
      det.addEventListener('toggle', () => {
        const id = String(det.dataset.histId || '');
        if (det.open) openIds.add(id);
        else openIds.delete(id);
      });
    });
    main.querySelectorAll('[data-open-file]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const path = btn.dataset.openFile;
        if (path && api?.openInMap) api.openInMap('f:' + path);
      });
    });
  }

  function renderStatus(main, api) {
    activeMain = main;
    activeApi = api;
    paint(main, api);
    if (SERVER) loadStatus();
  }

  window.addEventListener('zl-refresh', (ev) => {
    if (ev.detail) applyStatus(ev.detail);
  });

  window.ZL_EXTRA_VIEWS = Object.assign(window.ZL_EXTRA_VIEWS || {}, {
    status: renderStatus,
  });
  window.ZL_REFRESH_STATUS = {
    get: () => statusData,
    reload: loadStatus,
    trigger: triggerRefresh,
    setAuto: toggleAutoRefresh,
  };

  if (SERVER) loadStatus();
  if (location.hash === '#view=status') window.ZL_SHOW_VIEW?.('status');
})();
