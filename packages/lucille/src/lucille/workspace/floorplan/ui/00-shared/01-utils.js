// lucille: shared frontend utilities exposed on window.ZL_UTIL.
// Pure helpers with zero DOM side effects on load; safe in Node tests without
// window.Floorplan or window.FLOORPLAN_SERVER.
(() => {
  'use strict';

  function escapeHtml(value) {
    const sc = typeof window !== 'undefined' ? window.Floorplan : null;
    if (sc && typeof sc.h === 'function') return sc.h(value);
    return String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  async function parseJsonResponse(res) {
    const text = await res.text();
    let data = null;
    if (text) {
      try { data = JSON.parse(text); } catch { /* non-JSON body */ }
    }
    return { ok: res.ok, status: res.status, data, text };
  }

  async function apiFetch(path, opts = {}) {
    const server = opts.server !== undefined
      ? opts.server
      : (typeof window !== 'undefined' ? window.FLOORPLAN_SERVER : null);
    if (!server) throw new Error('Live server not available');
    const headers = { ...(opts.headers || {}) };
    if (server.token !== undefined && !Object.keys(headers).some((k) => k.toLowerCase() === 'x-floorplan-token')) {
      headers['X-Floorplan-Token'] = server.token;
    }
    const hasContentType = Object.keys(headers).some((k) => k.toLowerCase() === 'content-type');
    if (opts.body !== undefined && !hasContentType) {
      headers['Content-Type'] = 'application/json';
    }
    const body = opts.body === undefined
      ? undefined
      : (typeof opts.body === 'string' ? opts.body : JSON.stringify(opts.body));
    const res = await fetch(path, {
      method: opts.method || 'GET',
      headers,
      body,
      cache: opts.cache ?? 'no-store',
      signal: opts.signal,
    });
    const text = await res.text();
    let payload = {};
    try { payload = text ? JSON.parse(text) : {}; } catch { payload = { error: text }; }
    if (!res.ok) {
      throw new Error(payload.error || `Request failed (${res.status})`);
    }
    return payload;
  }

  function downloadBlob(blob, filename, revokeMs = 4000) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), revokeMs);
  }

  function downloadDataUrl(dataUrl, filename) {
    const a = document.createElement('a');
    a.href = dataUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  function breakAtDots(text) {
    return escapeHtml(text).replace(/\./g, '.<wbr>');
  }

  function cssEscape(val) {
    const s = String(val ?? '');
    if (typeof CSS !== 'undefined' && typeof CSS.escape === 'function') {
      return CSS.escape(s);
    }
    return s.replace(/([!"#$%&'()*+,./:;<=>?@[\\\]^`{|}~])/g, '\\$1');
  }

  function onActivateKey(el, fn, opts = {}) {
    if (!el || typeof el.addEventListener !== 'function') return;
    const nestedSel = opts.ignoreNested === true
      ? 'button, a, input, select, [data-stop-row]'
      : (typeof opts.ignoreNested === 'string' ? opts.ignoreNested : '');
    el.addEventListener('keydown', (ev) => {
      if (ev.defaultPrevented) return;
      if (ev.key !== 'Enter' && ev.key !== ' ') return;
      if (nestedSel && ev.target && typeof ev.target.closest === 'function') {
        const nested = ev.target.closest(nestedSel);
        if (nested && nested !== el) return;
      }
      ev.preventDefault();
      if (opts.stopPropagation) ev.stopPropagation();
      fn(ev);
    });
  }

  // Drag a scrollable viewport to pan without triggering a click on drag release.
  function bindDragPan(scroll) {
    if (!scroll || typeof scroll.addEventListener !== 'function') return;
    let start = null;
    let suppressClick = null;
    let suppressTimer = null;
    const clearSuppressor = () => {
      if (suppressTimer !== null) {
        clearTimeout(suppressTimer);
        suppressTimer = null;
      }
      if (suppressClick) {
        scroll.removeEventListener?.('click', suppressClick, { capture: true });
        suppressClick = null;
      }
    };
    const unbindWindow = () => {
      if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
        window.removeEventListener('mouseup', end);
        window.removeEventListener('blur', cancel);
      }
    };
    const end = () => {
      if (!start) return;
      const moved = start.moved;
      start = null;
      scroll.classList.remove('panning');
      unbindWindow();
      if (moved) {
        clearSuppressor();
        suppressClick = (e) => {
          e.stopPropagation();
          clearSuppressor();
        };
        scroll.addEventListener('click', suppressClick, { capture: true });
        suppressTimer = setTimeout(clearSuppressor, 0);
      }
    };
    const cancel = () => {
      if (!start) return;
      start = null;
      scroll.classList.remove('panning');
      unbindWindow();
    };
    scroll.addEventListener('mousedown', (ev) => {
      if (ev.button !== 0) return;
      start = { x: ev.clientX, y: ev.clientY, left: scroll.scrollLeft, top: scroll.scrollTop, moved: false };
      if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
        window.addEventListener('mouseup', end);
        window.addEventListener('blur', cancel);
      }
    });
    scroll.addEventListener('mousemove', (ev) => {
      if (!start) return;
      const dx = ev.clientX - start.x;
      const dy = ev.clientY - start.y;
      if (!start.moved && Math.abs(dx) + Math.abs(dy) < 4) return;
      start.moved = true;
      scroll.classList.add('panning');
      scroll.scrollLeft = start.left - dx;
      scroll.scrollTop = start.top - dy;
      ev.preventDefault();
    });
    scroll.addEventListener('mouseup', end);
    scroll.addEventListener('mouseleave', cancel);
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

  function trunc(text, maxLen) {
    const s = String(text ?? '');
    return s.length > maxLen ? s.slice(0, maxLen - 1) + '…' : s;
  }

  // Debounced datalist picker: typing filters without stealing focus; a datalist
  // pick (insertReplacementText / programmatic undefined inputType), Enter, or
  // change commits the selection.
  function bindDatalistPicker(input, opts = {}) {
    if (!input || typeof input.addEventListener !== 'function') {
      return { cancel: () => {} };
    }
    const delay = typeof opts.delay === 'number' ? opts.delay : 150;
    let timer = null;
    const cancel = () => {
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
    };
    input.addEventListener('input', (ev) => {
      cancel();
      const val = input.value;
      if (opts.onInput && opts.onInput(val, ev) === false) return;
      if (ev?.inputType === 'insertReplacementText' || ev?.inputType === undefined) {
        const shouldCommit = typeof opts.canInstantCommit === 'function'
          ? opts.canInstantCommit(val, ev)
          : Boolean(String(val || '').trim());
        if (shouldCommit && opts.onCommit?.(val, ev) !== false) return;
        opts.onFilter?.(val);
        return;
      }
      timer = setTimeout(() => {
        timer = null;
        if (input.isConnected === false) return;
        opts.onFilter?.(input.value);
      }, delay);
    });
    input.addEventListener('keydown', (ev) => {
      if (ev.key !== 'Enter') return;
      if (opts.preventEnterDefault) ev.preventDefault();
      cancel();
      opts.onCommit?.(input.value, ev);
    });
    input.addEventListener('change', (ev) => {
      cancel();
      opts.onCommit?.(input.value, ev);
    });
    return { cancel };
  }

  if (typeof window !== 'undefined') {
    window.ZL_UTIL = Object.freeze({
      apiFetch,
      parseJsonResponse,
      downloadBlob,
      downloadDataUrl,
      breakAtDots,
      cssEscape,
      onActivateKey,
      bindDragPan,
      formatDuration,
      formatTime,
      formatRelative,
      trunc,
      bindDatalistPicker,
    });
  }
})();
