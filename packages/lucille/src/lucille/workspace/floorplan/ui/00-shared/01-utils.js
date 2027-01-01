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

  function prefersReducedMotion() {
    try {
      return Boolean(
        typeof window !== 'undefined'
        && typeof window.matchMedia === 'function'
        && window.matchMedia('(prefers-reduced-motion: reduce)').matches,
      );
    } catch {
      return false;
    }
  }

  // Drag a scrollable viewport to pan without triggering a click on drag release.
  // Uses Pointer Events + setPointerCapture where available (mouse + touch) with
  // smooth release momentum glide; falls back to mouse events in minimal test DOMs.
  function bindDragPan(scroll) {
    if (!scroll || typeof scroll.addEventListener !== 'function') return;
    const usePointer = typeof PointerEvent !== 'undefined' || 'onpointerdown' in scroll;
    let start = null;
    let suppressClick = null;
    let suppressTimer = null;
    let inertiaRaf = 0;
    let lastMoveEv = null;

    const nowMs = () => (
      typeof performance !== 'undefined' && typeof performance.now === 'function'
        ? performance.now()
        : Date.now()
    );

    const stopInertia = () => {
      if (inertiaRaf) {
        if (typeof cancelAnimationFrame === 'function') cancelAnimationFrame(inertiaRaf);
        inertiaRaf = 0;
      }
    };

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

    const releaseCapture = (st) => {
      if (!st || !st.captured || typeof st.pointerId !== 'number') return;
      st.captured = false;
      try { scroll.releasePointerCapture?.(st.pointerId); } catch { /* already released */ }
    };

    const unbindWindow = () => {
      if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
        if (usePointer) {
          window.removeEventListener('pointermove', onMove);
          window.removeEventListener('pointerup', onEnd);
          window.removeEventListener('pointercancel', onCancel);
        } else {
          window.removeEventListener('mousemove', onMove);
          window.removeEventListener('mouseup', onEnd);
        }
        window.removeEventListener('blur', onCancel);
      }
    };

    const startInertia = (vx, vy) => {
      if (prefersReducedMotion() || typeof requestAnimationFrame !== 'function') return;
      const speed = Math.hypot(vx, vy);
      if (speed < 0.12) return;
      // Cap extreme flick velocities so scroll remains controllable
      const maxSpeed = 3.5;
      const scale = speed > maxSpeed ? maxSpeed / speed : 1;
      let curVx = vx * scale;
      let curVy = vy * scale;
      let prevT = nowMs();

      const step = () => {
        inertiaRaf = 0;
        if (scroll.isConnected === false) return;
        const t = nowMs();
        const dt = Math.min(48, Math.max(1, t - prevT));
        prevT = t;
        const beforeLeft = scroll.scrollLeft;
        const beforeTop = scroll.scrollTop;
        scroll.scrollLeft = beforeLeft - curVx * dt;
        scroll.scrollTop = beforeTop - curVy * dt;
        const decay = Math.pow(0.92, dt / 16.67);
        curVx *= decay;
        curVy *= decay;
        const moved = Math.abs(scroll.scrollLeft - beforeLeft) > 0.1
          || Math.abs(scroll.scrollTop - beforeTop) > 0.1;
        if (!moved || Math.hypot(curVx, curVy) < 0.03) return;
        inertiaRaf = requestAnimationFrame(step);
      };
      inertiaRaf = requestAnimationFrame(step);
    };

    const onEnd = (ev) => {
      if (!start) return;
      if (usePointer && ev && typeof ev.pointerId === 'number' && ev.pointerId !== start.pointerId) return;
      const st = start;
      start = null;
      lastMoveEv = null;
      releaseCapture(st);
      scroll.classList.remove('panning');
      unbindWindow();
      if (st.moved) {
        clearSuppressor();
        suppressClick = (e) => {
          e.stopPropagation();
          clearSuppressor();
        };
        scroll.addEventListener('click', suppressClick, { capture: true });
        suppressTimer = setTimeout(clearSuppressor, 0);
        if (nowMs() - st.lastTime < 80) {
          startInertia(st.vx, st.vy);
        }
      }
    };

    const onCancel = (ev) => {
      if (!start) return;
      if (usePointer && ev && typeof ev.pointerId === 'number' && ev.pointerId !== start.pointerId) return;
      const st = start;
      start = null;
      lastMoveEv = null;
      releaseCapture(st);
      scroll.classList.remove('panning');
      unbindWindow();
    };

    const onDown = (ev) => {
      stopInertia();
      lastMoveEv = null;
      if (usePointer) {
        if (ev.isPrimary === false || ev.pointerType === 'touch') return;
        if ((ev.pointerType === 'mouse' || !ev.pointerType) && ev.button !== 0) return;
        if (start) return;
      } else if (ev.button !== 0) {
        return;
      }
      const t = nowMs();
      start = {
        x: ev.clientX,
        y: ev.clientY,
        lastX: ev.clientX,
        lastY: ev.clientY,
        lastTime: t,
        vx: 0,
        vy: 0,
        left: scroll.scrollLeft,
        top: scroll.scrollTop,
        moved: false,
        pointerId: usePointer && typeof ev.pointerId === 'number' ? ev.pointerId : null,
        captured: false,
      };
      if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
        if (usePointer) {
          window.addEventListener('pointermove', onMove);
          window.addEventListener('pointerup', onEnd);
          window.addEventListener('pointercancel', onCancel);
        } else {
          window.addEventListener('mousemove', onMove);
          window.addEventListener('mouseup', onEnd);
        }
        window.addEventListener('blur', onCancel);
      }
    };

    const onMove = (ev) => {
      if (!start || ev === lastMoveEv) return;
      if (usePointer && typeof ev.pointerId === 'number' && ev.pointerId !== start.pointerId) return;
      lastMoveEv = ev;
      const dx = ev.clientX - start.x;
      const dy = ev.clientY - start.y;
      if (!start.moved && Math.abs(dx) + Math.abs(dy) < 4) return;
      if (!start.moved) {
        start.moved = true;
        scroll.classList.add('panning');
        if (usePointer && typeof start.pointerId === 'number' && typeof scroll.setPointerCapture === 'function') {
          try {
            scroll.setPointerCapture(start.pointerId);
            start.captured = true;
          } catch { /* ignore capture errors */ }
        }
      }
      const t = nowMs();
      const dt = t - start.lastTime;
      if (dt > 0 && dt < 120) {
        const instVx = (ev.clientX - start.lastX) / dt;
        const instVy = (ev.clientY - start.lastY) / dt;
        start.vx = start.vx * 0.4 + instVx * 0.6;
        start.vy = start.vy * 0.4 + instVy * 0.6;
      } else if (dt >= 120) {
        start.vx = 0;
        start.vy = 0;
      }
      start.lastX = ev.clientX;
      start.lastY = ev.clientY;
      start.lastTime = t;
      scroll.scrollLeft = start.left - dx;
      scroll.scrollTop = start.top - dy;
      ev.preventDefault?.();
    };

    if (usePointer) {
      scroll.addEventListener('pointerdown', onDown);
      scroll.addEventListener('pointermove', onMove);
      scroll.addEventListener('pointerup', onEnd);
      scroll.addEventListener('pointercancel', onCancel);
    } else {
      scroll.addEventListener('mousedown', onDown);
      scroll.addEventListener('mousemove', onMove);
      scroll.addEventListener('mouseup', onEnd);
    }
    scroll.addEventListener('wheel', stopInertia, { passive: true });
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
      prefersReducedMotion,
      bindDragPan,
      formatDuration,
      formatTime,
      formatRelative,
      trunc,
      bindDatalistPicker,
    });
  }
})();
