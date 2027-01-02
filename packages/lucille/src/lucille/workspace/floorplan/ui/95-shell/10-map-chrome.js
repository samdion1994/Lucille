// lucille: Stitch shell full-map chrome integration, accessibility bridges,
// and clickable AI engine / provider selector.
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;
  const { SC, h, hk, SERVER, projectName, parseJsonResponse } = S;

  // Enforce single Catppuccin Frappé dark theme
  try {
    if (window.floorplanTheme) window.floorplanTheme.set('dark');
    else document.documentElement.setAttribute('data-theme', 'dark');
  } catch { /* ignore */ }

  const mobileMq = window.matchMedia('(max-width: 640px)');

  // Lift #tooltip out of #stage's stacking context so it is never clipped behind #panel
  const mapTooltip = document.getElementById('tooltip');
  if (mapTooltip && !document.getElementById('zl-tip-layer')) {
    const tipLayer = document.createElement('div');
    tipLayer.id = 'zl-tip-layer';
    document.body.appendChild(tipLayer);
    tipLayer.appendChild(mapTooltip);
  }

  // Group #flowbar buttons into a compact controls row for vertical mobile stacking
  const flowbarEl = document.getElementById('flowbar');
  if (flowbarEl) {
    const enhanceFlowbar = () => {
      const prev = flowbarEl.querySelector('#fl-prev');
      const next = flowbarEl.querySelector('#fl-next');
      const exit = flowbarEl.querySelector('#fl-x');
      if (prev && !prev.getAttribute('aria-label')) prev.setAttribute('aria-label', 'Previous step');
      if (next && !next.getAttribute('aria-label')) next.setAttribute('aria-label', 'Next step');
      if (exit && !exit.getAttribute('aria-label')) exit.setAttribute('aria-label', 'Exit flow');
      if (flowbarEl.querySelector(':scope > .zl-flow-ctrls')) return;
      const btns = [...flowbarEl.querySelectorAll(':scope > button')];
      if (!btns.length) return;
      const row = document.createElement('div');
      row.className = 'zl-flow-ctrls';
      for (const b of btns) row.appendChild(b);
      flowbarEl.appendChild(row);
    };
    new MutationObserver(enhanceFlowbar).observe(flowbarEl, { childList: true });
    enhanceFlowbar();
  }

  // Keep mobile #ask-input placeholder concise so it never truncates mid-word
  function syncAskPlaceholder() {
    const askInput = document.getElementById('ask-input');
    if (!askInput) return;
    if (mobileMq.matches) {
      askInput.placeholder = askInput.disabled ? 'Ask unavailable' : 'Ask codebase…';
    } else {
      askInput.placeholder = askInput.disabled ? 'Asking is unavailable' : `Ask anything about ${projectName}…`;
    }
  }
  mobileMq.addEventListener('change', syncAskPlaceholder);

  // Inject always-visible "Search code" button into Full Map #topbar next to #search / #search-btn
  function injectMapCodeSearchButton() {
    const mapTopbar = document.getElementById('topbar')
      || document.querySelector?.('body > header:not(#zl-global-topbar)')
      || document.querySelector?.('header:not(#zl-global-topbar)');
    if (!mapTopbar) return null;
    if (!mapTopbar.id) mapTopbar.id = 'topbar';
    const existing = document.getElementById('zl-map-code-search-btn');
    if (existing) return existing;

    const btn = document.createElement('button');
    btn.type = 'button';
    btn.setAttribute('type', 'button');
    btn.id = 'zl-map-code-search-btn';
    btn.className = 'btn zl-map-code-search-btn';
    const tip = 'Search source code across all files (Ctrl+Shift+F)';
    btn.title = tip;
    btn.setAttribute('title', tip);
    btn.setAttribute('aria-label', tip);
    btn.innerHTML = `${S.ICONS?.code || ''}<span class="zl-map-cs-txt">Search code</span><span class="kbd zl-map-cs-kbd">Ctrl+Shift+F</span>`;
    btn.addEventListener('click', (ev) => {
      ev.preventDefault?.();
      ev.stopPropagation?.();
      const searchEl = document.getElementById('search');
      const prefill = searchEl && typeof searchEl.value === 'string'
        ? searchEl.value.trim()
        : '';
      document.getElementById('palette')?.classList?.remove?.('open');
      if (typeof S.openCodeSearch === 'function') {
        S.openCodeSearch(prefill, { triggerEl: btn });
      } else if (typeof window.ZL_OPEN_CODE_SEARCH === 'function') {
        window.ZL_OPEN_CODE_SEARCH(prefill, { triggerEl: btn });
      } else if (typeof window.ZL_CODE_SEARCH?.open === 'function') {
        window.ZL_CODE_SEARCH.open(prefill, { triggerEl: btn });
      }
    });

    const searchInBar = mapTopbar.querySelector?.('#search');
    const searchBtnInBar = mapTopbar.querySelector?.('#search-btn');
    const anchor = searchInBar || searchBtnInBar;
    if (anchor && anchor.parentNode) {
      const parent = anchor.parentNode;
      if (typeof parent.insertBefore === 'function') {
        parent.insertBefore(btn, anchor.nextSibling || null);
      } else {
        parent.appendChild?.(btn);
      }
    } else {
      const hc = mapTopbar.querySelector?.('.hc');
      (hc || mapTopbar).appendChild?.(btn);
    }
    return btn;
  }

  // Ensure Full Map icon-only controls and inputs have accessible names
  function syncMapA11y() {
    const labels = [
      ['#z-out', 'Zoom out'],
      ['#z-fit', 'Fit map to view'],
      ['#z-in', 'Zoom in'],
      ['#ask-send', 'Ask question'],
      ['#ask-input', 'Ask a question about the codebase'],
      ['#tour .tx', 'Close tour'],
    ];
    for (const [sel, label] of labels) {
      const el = document.querySelector(sel);
      if (el && !el.getAttribute('aria-label')) el.setAttribute('aria-label', label);
    }
    injectMapCodeSearchButton();
    syncAskPlaceholder();
  }
  syncMapA11y();

  // ---------- Clickable Ask Engine / Provider Selector ----------
  const ENGINE_LABELS = { claude: 'Claude Code', copilot: 'GitHub Copilot' };
  const engineMenu = document.createElement('div');
  engineMenu.id = 'zl-engine-menu';
  engineMenu.setAttribute('role', 'menu');
  engineMenu.setAttribute('aria-label', 'AI provider');
  engineMenu.hidden = true;
  document.body.appendChild(engineMenu);
  let engineMenuAnchor = null;

  const currentEngineId = () => SERVER?.want || SERVER?.engine || 'claude';
  const currentEngineName = () => ENGINE_LABELS[currentEngineId()] || currentEngineId();
  const engineAvailable = (id) => (SERVER?.engines ? !!SERVER.engines[id] : SERVER?.engine === id);

  function closeEngineMenu(restoreFocus = false) {
    if (engineMenu.hidden) return;
    engineMenu.hidden = true;
    if (engineMenuAnchor) {
      engineMenuAnchor.setAttribute('aria-expanded', 'false');
      if (restoreFocus && engineMenuAnchor.isConnected) {
        try { engineMenuAnchor.focus(); } catch { /* ignore */ }
      }
      engineMenuAnchor = null;
    }
  }

  function syncEngineBadges() {
    const id = currentEngineId();
    const ok = !!(SERVER && SERVER.cli && SERVER.engine);
    const label = ENGINE_LABELS[id] || id;
    const mapBadge = document.getElementById('ask-engine');
    if (mapBadge) {
      mapBadge.innerHTML = `<i></i>${h(label)} ▾`;
      mapBadge.classList.toggle('off', !ok);
      mapBadge.classList.toggle('ok', ok);
      mapBadge.setAttribute('aria-haspopup', 'menu');
      mapBadge.setAttribute('aria-expanded', String(!engineMenu.hidden && engineMenuAnchor === mapBadge));
      if (!mapBadge.hasAttribute('tabindex')) mapBadge.setAttribute('tabindex', '0');
      if (!mapBadge.hasAttribute('role')) mapBadge.setAttribute('role', 'button');
      mapBadge.title = 'Click to choose AI provider / harness';
    }
    const homeBadge = document.getElementById('zl-home-engine');
    if (homeBadge) {
      homeBadge.innerHTML = `<i></i>${h(label)} ▾`;
      homeBadge.classList.toggle('off', !ok);
      homeBadge.setAttribute('aria-haspopup', 'menu');
      homeBadge.setAttribute('aria-expanded', String(!engineMenu.hidden && engineMenuAnchor === homeBadge));
    }
    if (SERVER) {
      const askInput = document.getElementById('ask-input');
      const askSend = document.getElementById('ask-send');
      if (askInput) askInput.disabled = !ok;
      if (askSend) askSend.disabled = !ok;
      const askWarn = document.getElementById('ask-warn');
      if (askWarn) askWarn.hidden = ok;
    }
    syncAskPlaceholder();
  }

  async function chooseEngine(id) {
    closeEngineMenu(true);
    if (!SERVER?.token) return;
    try {
      const resp = await fetch('/api/engine', {
        method: 'POST',
        headers: { 'content-type': 'application/json', 'x-floorplan-token': SERVER.token },
        body: JSON.stringify({ engine: id }),
      });
      const { ok, status, data: res } = await parseJsonResponse(resp);
      if (ok && res && res.ok) {
        const changed = res.engine !== SERVER.engine;
        SERVER.engine = res.engine;
        SERVER.want = res.want;
        SERVER.cli = res.cli;
        SERVER.version = res.version;
        // the map's Ask bar reads its own state: start it over on the new
        // provider (and drop the old provider's conversation), then badge it
        SC.refreshEngine?.();
        // a failure line still open names the old provider: when the provider
        // changed, say so instead (the question, its diagnostic and any pins
        // stay as they were, and nothing is retried or copied into the Ask bar)
        if (changed) {
          document.querySelectorAll('#ask-sheet:not([hidden]) .err').forEach((err) => {
            err.textContent = 'This failed with the previous provider. Ask again to try the new one.';
          });
        }
        syncEngineBadges();
      } else {
        SC.toast?.(res?.error || (!ok ? `The provider could not be switched (HTTP ${status}).` : 'The provider could not be switched.'));
      }
    } catch {
      SC.toast?.('The provider could not be switched.');
    }
  }

  function openEngineMenu(anchor) {
    if (!SERVER?.token) return;
    if (!engineMenu.hidden && engineMenuAnchor === anchor) {
      closeEngineMenu(true);
      return;
    }
    closeEngineMenu(false);
    engineMenuAnchor = anchor;
    const active = currentEngineId();
    engineMenu.innerHTML = Object.entries(ENGINE_LABELS).map(([id, name]) => {
      const avail = engineAvailable(id);
      const isActive = id === active;
      const disabled = !avail && !isActive;
      return `<button type="button" role="menuitem" class="zl-eng-opt ${isActive ? 'active' : ''}" data-eng="${hk(id)}" ${disabled ? 'disabled title="CLI not found on PATH"' : ''}>
        <span>${h(name)}</span>
        <span class="st">${isActive ? 'Active' : avail ? 'Ready' : 'Not found'}</span>
      </button>`;
    }).join('');
    engineMenu.querySelectorAll('[data-eng]').forEach((b) => {
      if (b.disabled) return;
      b.addEventListener('click', (ev) => { ev.stopPropagation(); chooseEngine(b.dataset.eng); });
    });
    const rect = anchor.getBoundingClientRect();
    engineMenu.hidden = false;
    anchor.setAttribute('aria-expanded', 'true');
    const mh = engineMenu.offsetHeight || 90;
    const top = rect.top > mh + 12 ? rect.top - mh - 6 : rect.bottom + 6;
    engineMenu.style.top = Math.max(8, top) + 'px';
    engineMenu.style.left = Math.min(window.innerWidth - 210, Math.max(8, rect.left)) + 'px';
    const enabledOpts = [...engineMenu.querySelectorAll('[role="menuitem"]:not(:disabled)')];
    const focusTarget = enabledOpts.find((b) => b.classList.contains('active')) || enabledOpts[0];
    if (focusTarget) {
      try { focusTarget.focus(); } catch { /* ignore */ }
    }
  }

  engineMenu.addEventListener('keydown', (ev) => {
    if (engineMenu.hidden) return;
    const opts = [...engineMenu.querySelectorAll('[role="menuitem"]:not(:disabled)')];
    if (!opts.length) return;
    const cur = opts.indexOf(document.activeElement);
    if (ev.key === 'ArrowDown') {
      ev.preventDefault();
      ev.stopPropagation();
      opts[(cur + 1) % opts.length].focus();
    } else if (ev.key === 'ArrowUp') {
      ev.preventDefault();
      ev.stopPropagation();
      opts[(cur - 1 + opts.length) % opts.length].focus();
    } else if (ev.key === 'Home') {
      ev.preventDefault();
      ev.stopPropagation();
      opts[0].focus();
    } else if (ev.key === 'End') {
      ev.preventDefault();
      ev.stopPropagation();
      opts[opts.length - 1].focus();
    } else if (ev.key === 'Tab') {
      closeEngineMenu(false);
    }
  });

  document.addEventListener('click', (ev) => {
    if (!engineMenu.hidden && !engineMenu.contains(ev.target)) closeEngineMenu(false);
  });

  const mapAskEngine = document.getElementById('ask-engine');
  if (mapAskEngine) {
    mapAskEngine.addEventListener('click', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      openEngineMenu(mapAskEngine);
    });
    mapAskEngine.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' || ev.key === ' ' || ev.key === 'ArrowDown') {
        ev.preventDefault();
        ev.stopPropagation();
        openEngineMenu(mapAskEngine);
      }
    });
    new MutationObserver(() => {
      if (!mapAskEngine.textContent.includes('▾')) syncEngineBadges();
      else syncAskPlaceholder();
    }).observe(mapAskEngine, { childList: true });
    syncEngineBadges();
  }

  // ---------- Map Edge-Click → Contract Split & Bidirectional Sync ----------
  const G = S.G || SC.graph || {};
  const mapFiles = S.files || G.files || [];
  const mapNodes = S.nodes || G.nodes || [];
  const mapLinks = S.links || G.links || [];
  const mapCode = S.codeMap || G.code || {};
  const mapFileByPath = new Map(mapFiles.map((f) => [f.p, f]));
  const mapNodeById = new Map(mapNodes.map((n) => [n.id, n]));

  const SPLIT_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2"/><line x1="12" y1="4" x2="12" y2="20"/></svg>';

  const normPath = (p) => String(p || '').replace(/^f:/, '').replace(/\\/g, '/').replace(/^\.?\//, '').trim();
  const pathStem = (p) => {
    const clean = normPath(p);
    if (!clean) return '';
    return clean.split('/').pop().replace(/\.[^.]+$/, '').toUpperCase();
  };
  const unwrapItemId = (rawId) => {
    const id = String(rawId || '');
    if (!id) return '';
    if (id.startsWith('x:in:')) return id.slice(5);
    if (id.startsWith('x:out:')) return id.slice(6);
    if (id.startsWith('m:')) return 'f:' + id.slice(2);
    if (id.startsWith('s:')) {
      const hash = id.indexOf('#');
      return 'f:' + (hash > 2 ? id.slice(2, hash) : id.slice(2));
    }
    if (id.startsWith('r:')) {
      const r = (S.routes || G.routes || [])[+id.slice(2)];
      return r?.f ? 'f:' + r.f : id;
    }
    return id;
  };
  const isJclPath = (p) => {
    const f = mapFileByPath.get(p);
    return (f && (f.kind === 'job' || String(f.l || '').toUpperCase() === 'JCL')) || /\.(jcl|proc)$/i.test(p);
  };
  const isCopyPath = (p) => {
    const f = mapFileByPath.get(p);
    return (f && (f.kind === 'copybook' || String(f.l || '').toUpperCase() === 'COPYBOOK')) || /\.(cpy|copy|inc)$/i.test(p);
  };
  const isStoreNodeId = (id) => {
    const real = unwrapItemId(id);
    if (!real.startsWith('n:')) return false;
    const nid = real.slice(2);
    return nid.startsWith('ext.datasets.') || nid.startsWith('ext.db2.') || nid.startsWith('ext.ims.') || nid.startsWith('ext.cics.') || nid.startsWith('dr.');
  };
  const storeNameOf = (id) => {
    const real = unwrapItemId(id);
    if (!real.startsWith('n:')) return '';
    const nid = real.slice(2);
    const n = mapNodeById.get(nid);
    if (n?.dataset) return n.dataset;
    if (isStoreNodeId(real)) return n?.label || nid.replace(/^(ext\.(datasets|db2|ims|cics)\.|dr\.[^.]+\.)/, '');
    return '';
  };
  function findStoreSchemaFile(nameOrId) {
    const raw = String(nameOrId || '').trim();
    if (!raw) return null;
    const upper = raw.toUpperCase();
    for (const d of S.datasets || G.datasets || []) {
      if (!d || String(d.name || '').toUpperCase() !== upper) continue;
      const layout = (d.layouts || []).find((l) => l?.source?.path);
      if (layout?.source?.path) {
        return {
          path: normPath(layout.source.path),
          line: layout.source.line || 0,
          label: layout.source.member || layout.source.path.split('/').pop() || d.name,
        };
      }
    }
    const dot = upper.lastIndexOf('.');
    const seg = dot > 0 ? upper.slice(dot + 1) : upper;
    for (const dr of G.devres || []) {
      if (!dr) continue;
      const dn = String(dr.name || '').toUpperCase();
      if (dn === upper || dn === seg) {
        const p = dr.schema?.source || dr.file || '';
        if (p) return { path: normPath(p), line: 0, label: dr.name || p.split('/').pop() };
      }
    }
    return null;
  }
  function resolveEntityFile(rawId) {
    const real = unwrapItemId(rawId);
    if (!real) return null;
    if (real.startsWith('f:')) {
      const p = normPath(real);
      const f = mapFileByPath.get(p);
      return p ? { path: p, line: 0, label: f?.name || p.split('/').pop() || p } : null;
    }
    if (real.startsWith('n:')) {
      const nid = real.slice(2);
      const n = mapNodeById.get(nid);
      if (n?.file) return { path: normPath(n.file), line: 0, label: n.label || n.file.split('/').pop() };
      const stName = storeNameOf(real);
      if (stName) {
        const schema = findStoreSchemaFile(stName);
        if (schema) return schema;
      }
      // Directory / domain node: pick best representative file belonging to it
      let best = null;
      for (const f of mapFiles) {
        if (!f?.p) continue;
        const ch = SC.chain ? SC.chain('f:' + f.p) : [];
        if (f.n === nid || ch.includes(real)) {
          const hasCode = Boolean(mapCode[f.p]);
          const score = (hasCode ? 100000 : 0) + (f.loc || 0);
          if (!best || score > best.score) best = { path: f.p, line: 0, label: f.name || f.p.split('/').pop(), score };
        }
      }
      if (best) return { path: best.path, line: 0, label: best.label };
    }
    if (real.startsWith('d:')) {
      const dirPrefix = real.slice(2).replace(/\/+$/, '') + '/';
      const f = mapFiles.find((x) => x?.p && x.p.startsWith(dirPrefix));
      if (f) return { path: f.p, line: 0, label: f.name || f.p.split('/').pop() };
    }
    return null;
  }
  function inferContractKind(edgeKind, leftPath, rightPath, hasStore) {
    if (isCopyPath(leftPath) || isCopyPath(rightPath)) return 'copy';
    if (isJclPath(leftPath) || isJclPath(rightPath)) return 'jcl';
    if (hasStore || edgeKind === 'data') return 'data';
    if (edgeKind === 'import') return isCopyPath(rightPath) ? 'copy' : 'call';
    return 'call';
  }
  function labelForItem(rawId, fallbackPath) {
    const real = unwrapItemId(rawId);
    try {
      const inf = real && SC.info ? SC.info(real) : null;
      if (inf?.name) return inf.name;
    } catch { /* ignore */ }
    if (fallbackPath) return mapFileByPath.get(fallbackPath)?.name || fallbackPath.split('/').pop() || fallbackPath;
    return real;
  }
  function findPeerProgramForStore(storeItemId, excludePath) {
    const real = unwrapItemId(storeItemId);
    for (const l of mapLinks) {
      if (l.b === real && l.a?.startsWith('f:')) {
        const p = normPath(l.a);
        if (p && p !== excludePath) return { path: p, line: 0, label: mapFileByPath.get(p)?.name || p.split('/').pop() };
      }
      if (l.a === real && l.b?.startsWith('f:')) {
        const p = normPath(l.b);
        if (p && p !== excludePath) return { path: p, line: 0, label: mapFileByPath.get(p)?.name || p.split('/').pop() };
      }
    }
    return null;
  }
  function resolveEdgeContract(e) {
    if (!e) return null;
    const edgeLinks = Array.isArray(e.links) ? e.links : [];
    const storeA = storeNameOf(e.a);
    const storeB = storeNameOf(e.b);
    let left = null;
    let right = null;
    let target = storeB || storeA || '';

    // 1. Prefer a direct file -> file underlying link
    const filePairs = [];
    for (const l of edgeLinks) {
      const ra = unwrapItemId(l.a);
      const rb = unwrapItemId(l.b);
      if (ra.startsWith('f:') && rb.startsWith('f:')) {
        const lp = normPath(ra);
        const rp = normPath(rb);
        if (lp && rp && lp !== rp) {
          const score = (mapCode[lp] ? 2 : 0) + (mapCode[rp] ? 2 : 0) + (l.w || 1);
          filePairs.push({ lp, rp, score, l });
        }
      }
    }
    if (filePairs.length) {
      filePairs.sort((x, y) => y.score - x.score);
      const top = filePairs[0];
      left = { path: top.lp, line: 0, label: labelForItem('f:' + top.lp, top.lp) };
      right = { path: top.rp, line: 0, label: labelForItem('f:' + top.rp, top.rp) };
      if (!target) target = right.label;
    }

    // 2. Program <-> Store link (resolve store's copybook/DDL/DBD or peer reader/writer)
    if (!left || !right) {
      for (const l of edgeLinks) {
        const ra = unwrapItemId(l.a);
        const rb = unwrapItemId(l.b);
        if (ra.startsWith('f:') && isStoreNodeId(rb)) {
          const lp = normPath(ra);
          const st = storeNameOf(rb);
          const schema = findStoreSchemaFile(st) || findPeerProgramForStore(rb, lp);
          if (lp && schema?.path) {
            left = { path: lp, line: 0, label: labelForItem(ra, lp) };
            right = schema;
            target = st || right.label;
            break;
          }
        } else if (isStoreNodeId(ra) && rb.startsWith('f:')) {
          const rp = normPath(rb);
          const st = storeNameOf(ra);
          const schema = findStoreSchemaFile(st) || findPeerProgramForStore(ra, rp);
          if (rp && schema?.path) {
            left = schema;
            right = { path: rp, line: 0, label: labelForItem(rb, rp) };
            target = st || left.label;
            break;
          }
        }
      }
    }

    // 3. Resolve edge endpoints directly
    if (!left || !right) {
      const aRes = resolveEntityFile(e.a);
      const bRes = resolveEntityFile(e.b);
      if (aRes && bRes && aRes.path !== bRes.path) {
        left = aRes;
        right = bRes;
      } else if (aRes && storeB) {
        const peer = findPeerProgramForStore(e.b, aRes.path);
        if (peer) { left = aRes; right = peer; target = storeB; }
      } else if (bRes && storeA) {
        const peer = findPeerProgramForStore(e.a, bRes.path);
        if (peer) { left = peer; right = bRes; target = storeA; }
      }
    }

    // 4. Fallback: pair two distinct files involved in edgeLinks
    if (!left || !right) {
      const uniq = [];
      for (const l of edgeLinks) {
        for (const end of [l.a, l.b]) {
          const r = unwrapItemId(end);
          if (r.startsWith('f:')) {
            const p = normPath(r);
            if (p && !uniq.includes(p)) uniq.push(p);
          }
        }
      }
      if (uniq.length >= 2) {
        left = { path: uniq[0], line: 0, label: labelForItem('f:' + uniq[0], uniq[0]) };
        right = { path: uniq[1], line: 0, label: labelForItem('f:' + uniq[1], uniq[1]) };
      }
    }

    if (!left?.path || !right?.path) return null;
    const hasStore = Boolean(storeA || storeB || e.k === 'data');
    const kind = inferContractKind(e.k, left.path, right.path, hasStore);
    const title = `${labelForItem(e.a, left.path)} → ${labelForItem(e.b, right.path)}`;
    return {
      leftPath: left.path,
      rightPath: right.path,
      leftLine: left.line || 0,
      rightLine: right.line || 0,
      leftLabel: left.label,
      rightLabel: right.label,
      kind,
      target: target || right.label,
      title,
    };
  }

  function findEdgeForSvgGroup(edgeG) {
    if (!edgeG || !SC.state?.edgeEls) return null;
    const eid = edgeG.dataset?.edgeId;
    if (eid && SC.state.edgeEls.has(eid)) return SC.state.edgeEls.get(eid).e;
    for (const rec of SC.state.edgeEls.values()) {
      if (rec.g === edgeG || rec.pg === edgeG) return rec.e;
    }
    return null;
  }

  function findNodeIdForSvgGroup(nodeG) {
    if (!nodeG || !SC.state?.chipEls) return '';
    if (nodeG.dataset?.id) return nodeG.dataset.id;
    for (const [id, g] of SC.state.chipEls.entries()) {
      if (g === nodeG) return id;
    }
    return '';
  }

  function stampStageDataAttrs() {
    if (SC.state?.chipEls) {
      for (const [id, g] of SC.state.chipEls.entries()) {
        if (g?.dataset && g.dataset.id !== id) g.dataset.id = id;
      }
    }
    if (SC.state?.edgeEls) {
      for (const [eid, rec] of SC.state.edgeEls.entries()) {
        for (const el of [rec.g, rec.pg]) {
          if (!el?.dataset) continue;
          el.dataset.edgeId = eid;
          el.dataset.a = rec.e.a;
          el.dataset.b = rec.e.b;
          el.dataset.k = rec.e.k;
        }
      }
    }
  }

  function hasCodeViewer() {
    if (typeof S.hasCodeViewer === 'function') return S.hasCodeViewer();
    if (window.FLOORPLAN_FEATURES && typeof window.FLOORPLAN_FEATURES.codeViewer === 'boolean') {
      return window.FLOORPLAN_FEATURES.codeViewer;
    }
    return typeof window.ZL_OPEN_CODE === 'function';
  }

  function injectEdgePanelContractButton(panelInfo) {
    if (!hasCodeViewer()) return;
    const panelEl = document.getElementById('panel');
    if (!panelEl) return;
    const sel = panelInfo?.selected ?? SC.state?.selected;
    const edgeId = sel && typeof sel === 'object' && sel.edge ? sel.edge : null;
    const isEdgePanelDom = Boolean(
      edgeId
      || (panelEl.querySelector('.ph .kind')?.textContent || '').toLowerCase().includes('connection'),
    );
    if (!isEdgePanelDom) return;

    const edgeObj = edgeId ? SC.state?.edgeEls?.get(edgeId)?.e : null;
    let contract = resolveEdgeContract(edgeObj);
    if (!contract) {
      // Fallback: pair two files listed in the panel's "Files involved" section
      const fileGos = [...panelEl.querySelectorAll('[data-go^="f:"]')]
        .map((a) => normPath(a.dataset.go))
        .filter(Boolean);
      const uniq = [...new Set(fileGos)];
      if (uniq.length >= 2) {
        contract = {
          leftPath: uniq[0],
          rightPath: uniq[1],
          kind: inferContractKind('', uniq[0], uniq[1], false),
          target: labelForItem('f:' + uniq[1], uniq[1]),
          leftLabel: labelForItem('f:' + uniq[0], uniq[0]),
          rightLabel: labelForItem('f:' + uniq[1], uniq[1]),
          title: (panelEl.querySelector('.pt')?.textContent || '').trim(),
        };
      }
    }
    if (!contract) return;

    let actions = panelEl.querySelector('.sec .actions');
    if (!actions) {
      const firstSec = panelEl.querySelector('.sec');
      if (!firstSec) return;
      actions = document.createElement('div');
      actions.className = 'actions';
      firstSec.appendChild(actions);
    }
    if (actions.querySelector('[data-zl-contract-split]')) return;
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn primary zl-contract-split-btn';
    btn.dataset.zlContractSplit = '1';
    btn.innerHTML = `${SPLIT_ICON}<span>Open Contract Split</span>`;
    btn.title = `Compare ${contract.leftLabel || contract.leftPath} ↔ ${contract.rightLabel || contract.rightPath}`;
    btn.addEventListener('click', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      window.ZL_OPEN_CONTRACT?.({ ...contract, triggerEl: btn });
    });
    actions.insertBefore(btn, actions.firstChild);
  }

  // Bidirectional sync state for #stage
  let lastCodeSyncDetail = null;

  function findVisibleNodesForSync(pathStr, targetStr, storeStr) {
    const hits = new Set();
    const chipEls = SC.state?.chipEls;
    if (!chipEls || !chipEls.size) return hits;
    const clean = normPath(pathStr);
    const stem = pathStem(clean);
    const wantStore = String(storeStr || '').trim().toUpperCase();
    const wantTarget = String(targetStr || '').trim().toUpperCase();

    if (clean) {
      for (const id of chipEls.keys()) {
        const real = unwrapItemId(id);
        if (real === 'f:' + clean) hits.add(id);
      }
      if (!hits.size && SC.chain) {
        const ch = SC.chain('f:' + clean) || [];
        for (const anc of ch) {
          if (anc === 'root') continue;
          if (chipEls.has(anc)) { hits.add(anc); break; }
          if (chipEls.has('x:in:' + anc)) { hits.add('x:in:' + anc); break; }
          if (chipEls.has('x:out:' + anc)) { hits.add('x:out:' + anc); break; }
        }
      }
    }

    const tokens = [wantStore, wantTarget, !hits.size ? stem : ''].filter(Boolean);
    if (tokens.length) {
      for (const id of chipEls.keys()) {
        const real = unwrapItemId(id);
        const st = storeNameOf(real).toUpperCase();
        const lbl = labelForItem(real, '').toUpperCase();
        const realStem = real.startsWith('f:') ? pathStem(real) : '';
        for (const tok of tokens) {
          if (
            (st && (st === tok || st.endsWith('.' + tok) || tok.endsWith('.' + st)))
            || (lbl && lbl === tok)
            || (realStem && realStem === tok)
          ) {
            hits.add(id);
            break;
          }
        }
      }
    }
    return hits;
  }

  function applyStageCodeSync(detail) {
    const stageEl = document.getElementById('stage');
    if (!stageEl) return;
    stageEl.querySelectorAll('.node.zl-sync-hi, .edge.zl-sync-hi').forEach((el) => el.classList.remove('zl-sync-hi'));
    if (!detail || !detail.active) return;
    stampStageDataAttrs();
    const chipEls = SC.state?.chipEls;
    const edgeEls = SC.state?.edgeEls;
    if (!chipEls) return;

    const srcHits = findVisibleNodesForSync(detail.sourcePath, '', '');
    const dstHits = findVisibleNodesForSync(detail.targetPath, detail.target, detail.storeName);
    const allNodeHits = new Set([...srcHits, ...dstHits]);
    for (const id of allNodeHits) {
      chipEls.get(id)?.classList.add('zl-sync-hi');
    }

    if (!edgeEls) return;
    const srcNorm = normPath(detail.sourcePath);
    const dstNorm = normPath(detail.targetPath);
    const wantStore = String(detail.storeName || detail.target || '').trim().toUpperCase();
    for (const rec of edgeEls.values()) {
      const e = rec.e;
      let match = (srcHits.has(e.a) && dstHits.has(e.b)) || (dstHits.has(e.a) && srcHits.has(e.b));
      if (!match && srcNorm && (dstNorm || wantStore)) {
        for (const l of e.links || []) {
          const la = unwrapItemId(l.a);
          const lb = unwrapItemId(l.b);
          const aIsSrc = la === 'f:' + srcNorm;
          const bIsSrc = lb === 'f:' + srcNorm;
          if (!aIsSrc && !bIsSrc) continue;
          const other = aIsSrc ? lb : la;
          if (dstNorm && other === 'f:' + dstNorm) { match = true; break; }
          if (wantStore) {
            const ost = storeNameOf(other).toUpperCase();
            const olbl = labelForItem(other, '').toUpperCase();
            if (ost === wantStore || ost.endsWith('.' + wantStore) || olbl === wantStore) {
              match = true;
              break;
            }
          }
        }
      }
      if (match) {
        rec.g?.classList.add('zl-sync-hi');
        rec.pg?.classList.add('zl-sync-hi');
      }
    }
  }

  function dispatchDiagramSync(detail) {
    if (!hasCodeViewer()) return;
    if (typeof window.dispatchEvent !== 'function' || typeof CustomEvent !== 'function') return;
    window.dispatchEvent(new CustomEvent('zl-diagram-sync', { detail }));
  }

  if (hasCodeViewer()) {
    const stageEl = document.getElementById('stage');
    if (stageEl) {
      // Capture-phase click & dblclick on #stage SVG edges (viewer.html stops click propagation on .edge)
      stageEl.addEventListener('click', (ev) => {
        if (!hasCodeViewer()) return;
        const edgeG = ev.target?.closest?.('.edge');
        if (!edgeG) return;
        const shouldOpen = Boolean(ev.shiftKey || ev.altKey || window.ZL_CODE_VIEWER?.isOpen?.());
        if (!shouldOpen) return;
        const edgeObj = findEdgeForSvgGroup(edgeG);
        const contract = resolveEdgeContract(edgeObj);
        if (!contract || typeof window.ZL_OPEN_CONTRACT !== 'function') return;
        if (ev.shiftKey || ev.altKey) {
          ev.preventDefault();
          ev.stopPropagation();
        }
        window.ZL_OPEN_CONTRACT({ ...contract, triggerEl: edgeG });
      }, true);

      stageEl.addEventListener('dblclick', (ev) => {
        if (!hasCodeViewer()) return;
        const edgeG = ev.target?.closest?.('.edge');
        if (!edgeG) return;
        const edgeObj = findEdgeForSvgGroup(edgeG);
        const contract = resolveEdgeContract(edgeObj);
        if (!contract || typeof window.ZL_OPEN_CONTRACT !== 'function') return;
        ev.preventDefault();
        ev.stopPropagation();
        window.ZL_OPEN_CONTRACT({ ...contract, triggerEl: edgeG });
      }, true);

      // Delegated hover -> emit zl-diagram-sync when Code Viewer is open
      let hoveredStageEl = null;
      let stageSyncEmitted = false;
      const clearStageHoverSync = () => {
        hoveredStageEl = null;
        if (stageSyncEmitted) {
          stageSyncEmitted = false;
          dispatchDiagramSync({ active: false });
        }
      };

      stageEl.addEventListener('mouseover', (ev) => {
        if (!hasCodeViewer()) return;
        const targetEl = ev.target?.closest?.('.node, .edge');
        if (targetEl === hoveredStageEl) return;
        if (!window.ZL_CODE_VIEWER?.isOpen?.()) {
          clearStageHoverSync();
          return;
        }
        if (!targetEl) {
          clearStageHoverSync();
          return;
        }
        hoveredStageEl = targetEl;
        stampStageDataAttrs();
        if (targetEl.classList.contains('node')) {
          const itemId = findNodeIdForSvgGroup(targetEl);
          if (!itemId) return;
          const resolved = resolveEntityFile(itemId);
          const stName = storeNameOf(itemId);
          const lbl = labelForItem(itemId, resolved?.path || '');
          const p = resolved?.path || '';
          const kind = stName ? 'data' : isCopyPath(p) ? 'copy' : isJclPath(p) ? 'jcl' : 'call';
          stageSyncEmitted = true;
          dispatchDiagramSync({
            active: true,
            path: p,
            target: lbl,
            storeName: stName,
            kind,
          });
        } else if (targetEl.classList.contains('edge')) {
          const edgeObj = findEdgeForSvgGroup(targetEl);
          if (!edgeObj) return;
          const contract = resolveEdgeContract(edgeObj);
          const stName = storeNameOf(edgeObj.b) || storeNameOf(edgeObj.a);
          stageSyncEmitted = true;
          dispatchDiagramSync({
            active: true,
            fromPath: contract?.leftPath || resolveEntityFile(edgeObj.a)?.path || '',
            toPath: contract?.rightPath || resolveEntityFile(edgeObj.b)?.path || '',
            target: contract?.target || labelForItem(edgeObj.b, ''),
            storeName: stName,
            kind: contract?.kind || (stName ? 'data' : 'call'),
          });
        }
      });

      stageEl.addEventListener('mouseout', (ev) => {
        if (!hoveredStageEl) return;
        const rel = ev.relatedTarget;
        if (rel && hoveredStageEl.contains(rel)) return;
        clearStageHoverSync();
      });
    }

    if (typeof window.addEventListener === 'function') {
      window.addEventListener('zl-code-sync', (ev) => {
        if (!hasCodeViewer()) return;
        const detail = ev?.detail || null;
        lastCodeSyncDetail = detail && detail.active ? detail : null;
        applyStageCodeSync(lastCodeSyncDetail);
      });
    }

    if (typeof SC.on === 'function') {
      SC.on('render', () => {
        if (!hasCodeViewer()) return;
        stampStageDataAttrs();
        if (lastCodeSyncDetail) applyStageCodeSync(lastCodeSyncDetail);
      });
      SC.on('panel', (panelInfo) => {
        injectEdgePanelContractButton(panelInfo);
      });
    }
    stampStageDataAttrs();
  }

  S.engineMenu = engineMenu;
  S.openEngineMenu = openEngineMenu;
  S.closeEngineMenu = closeEngineMenu;
  S.syncEngineBadges = syncEngineBadges;
  S.currentEngineName = currentEngineName;
  S.syncMapA11y = syncMapA11y;
  S.injectMapCodeSearchButton = injectMapCodeSearchButton;
})();
