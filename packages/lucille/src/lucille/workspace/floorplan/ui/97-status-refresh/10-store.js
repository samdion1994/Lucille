// lucille: Status & Options state store — live map refresh, native OS auto-watch,
// revision-guarded snapshot state, sidebar indicator, and server commands.
(() => {
  const SC = window.Floorplan;
  if (!SC) return;
  const G = SC.graph || {};
  const { h, hk } = SC;
  const SERVER = window.FLOORPLAN_SERVER || null;
  const FILE_SET = new Set((G.files || []).map((f) => f.p));
  const U = window.ZL_UTIL || {};

  // ---------- Client State ----------
  const state = {
    statusData: null,
    // A refresh or toggle command's error stays until the next command; a
    // failed status load is kept apart and clears once a valid snapshot
    // arrives (a live event or a later load).
    uiError: null,
    statusError: null,
    // Snapshots applied so far: a status GET that fails after a newer
    // snapshot arrived is not shown as an error.
    applied: 0,
    toggling: false,
    requesting: false,
    activeMain: null,
    activeApi: null,
    // The newest status revision applied: an older snapshot (a slow GET that
    // finishes after a newer event) is dropped.
    lastRevision: -1,
    openIds: new Set(),
    seededOpen: false,
  };

  async function apiFetch(path, opts = {}) {
    if (typeof U.apiFetch === 'function') {
      return U.apiFetch(path, { ...opts, server: SERVER });
    }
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

  function updateSidebarDot() {
    const dot = document.getElementById('zl-side-status-dot');
    const statusData = state.statusData;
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
    return Boolean(state.activeMain && state.activeMain.querySelector('#zl-status-root'));
  }

  const S = {
    SC,
    G,
    h,
    hk,
    SERVER,
    FILE_SET,
    state,
    paint: null,
    apiFetch,
    updateSidebarDot,
    onStatusView,
    repaint() {
      if (onStatusView() && typeof S.paint === 'function') {
        S.paint(state.activeMain, state.activeApi);
      }
    },
  };

  function applyStatus(next) {
    if (!next || typeof next !== 'object') return;
    if (typeof next.revision === 'number') {
      if (next.revision < state.lastRevision) return;
      if (next.revision === state.lastRevision) {
        if (!state.statusError) return;
        state.statusError = null;
        state.applied += 1;
        S.repaint();
        return;
      }
      state.lastRevision = next.revision;
    }
    state.statusData = next;
    state.applied += 1;
    state.statusError = null;
    if (!state.seededOpen && Array.isArray(next.history) && next.history.length) {
      state.seededOpen = true;
      const first = next.history[0];
      if ((first.counts?.total || 0) > 0 || first.status === 'error') {
        state.openIds.add(String(first.id));
      }
    }
    updateSidebarDot();
    S.repaint();
  }

  async function loadStatus() {
    if (!SERVER) return;
    const seen = state.applied;
    try {
      const data = await apiFetch('/api/refresh/status');
      applyStatus(data);
    } catch (err) {
      // a newer snapshot came while this GET ran: the view is current
      if (state.applied !== seen) return;
      state.statusError = err.message || 'Could not load refresh status';
      S.repaint();
    }
  }

  async function triggerRefresh() {
    // set before the first await: a second press before any status arrives
    // must not send a second request
    if (!SERVER || state.requesting) return;
    state.requesting = true;
    state.uiError = null;
    S.repaint();
    try {
      const res = await apiFetch('/api/refresh', { method: 'POST', body: {} });
      if (res.status) applyStatus(res.status);
    } catch (err) {
      state.uiError = err.message || 'Refresh request failed';
      // the user may have moved to another view meanwhile: keep the error
      // for when they come back
    } finally {
      state.requesting = false;
      S.repaint();
    }
  }

  async function toggleAutoRefresh(enabled) {
    if (!SERVER || state.toggling) return;
    state.toggling = true;
    state.uiError = null;
    S.repaint();
    try {
      const res = await apiFetch('/api/refresh/auto', {
        method: 'POST',
        body: { enabled },
      });
      if (res.status) applyStatus(res.status);
    } catch (err) {
      state.uiError = err.message || 'Could not update auto-refresh setting';
    } finally {
      state.toggling = false;
      S.repaint();
    }
  }

  S.applyStatus = applyStatus;
  S.loadStatus = loadStatus;
  S.triggerRefresh = triggerRefresh;
  S.toggleAutoRefresh = toggleAutoRefresh;
  window.ZL_STATUS = S;

  window.addEventListener('zl-refresh', (ev) => {
    if (ev.detail) applyStatus(ev.detail);
  });

  window.ZL_REFRESH_STATUS = {
    get: () => state.statusData,
    reload: loadStatus,
    trigger: triggerRefresh,
    setAuto: toggleAutoRefresh,
  };
})();
