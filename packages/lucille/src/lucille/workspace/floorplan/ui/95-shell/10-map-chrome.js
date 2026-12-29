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

  S.engineMenu = engineMenu;
  S.openEngineMenu = openEngineMenu;
  S.closeEngineMenu = closeEngineMenu;
  S.syncEngineBadges = syncEngineBadges;
  S.currentEngineName = currentEngineName;
  S.syncMapA11y = syncMapA11y;
})();
