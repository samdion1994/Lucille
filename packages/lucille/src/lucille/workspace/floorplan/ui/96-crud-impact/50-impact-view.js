// lucille: Impact of a change view, picker, blast-radius starters, and public exports.
(() => {
  'use strict';
  const C = window.ZL_CRUD;
  if (!C) return;
  const {
    SC,
    G,
    h,
    crud,
    files,
    MEMBER_KINDS,
    COPIED_KINDS,
    callers,
    callees,
    includers,
    changes,
    writers,
    readers,
    canon,
    impactOf,
    collectMapItems,
    showOnMap,
    renderCrud,
  } = C;

  const storeTypeLabel = C.storeTypeLabel || (() => '');
  const breakDots = C.breakDots || ((s) => (window.ZL_UTIL?.breakAtDots
    ? window.ZL_UTIL.breakAtDots(s)
    : h(s).replace(/\./g, '.<wbr>')));

  const SEARCH_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>';
  const CODE_ICON = C.CODE_ICON || '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>';
  const MAX_PICKER_OPTIONS = 100;

  const impactState = C.impactState || { target: '' };
  C.impactState = impactState;

  function bindPicker(input, opts = {}) {
    return window.ZL_UTIL?.bindDatalistPicker
      ? window.ZL_UTIL.bindDatalistPicker(input, opts)
      : { cancel: () => {} };
  }

  // what the impact view can be asked about: members (by f: id), then stores
  // (by index); a label two share gets its path or a number added
  function choices() {
    const out = [];
    for (const f of G.files || []) if (MEMBER_KINDS.includes(f.kind)) out.push({ label: `${f.name} (${f.kind})`, name: f.name, more: f.p, target: 'f:' + f.p });
    crud.stores.forEach((s, i) => out.push({ label: `${s.name} (${s.kind.replace('_', ' ')})`, name: s.name, more: `#${i + 1}`, target: i }));
    const seen = new Map();
    for (const o of out) seen.set(o.label, (seen.get(o.label) || 0) + 1);
    for (const o of out) if (seen.get(o.label) > 1) o.label = `${o.label.slice(0, -1)}, ${o.more})`;
    return out;
  }

  // what was typed: an exact label, else the same label in any case, else a
  // bare name ("cvact01y" for "CVACT01Y (copybook)") that only one option has
  function pickOption(options, typed) {
    const want = typed.trim().toUpperCase();
    if (!want) return null;
    const exact = options.find((o) => o.label === typed.trim());
    if (exact) return exact;
    // in any case, or by the bare name, only when one option matches: two
    // labels that differ in case alone, or two programs named B (their
    // paths in the label), must be picked from the list
    const unique = (test) => {
      const hits = options.filter(test);
      return hits.length === 1 ? hits[0] : null;
    };
    return unique((o) => o.label.toUpperCase() === want)
      || unique((o) => String(o.name).toUpperCase() === want)
      || routeOption(options, want);
  }

  // a bare transaction id (CAUP, or TRAN CAUP): the program of the one
  // transaction with that id, as impact.py's route_program
  function routeOption(options, want) {
    const id = want.replace(/^TRAN\s+/, '').trim();
    const found = new Set((G.routes || []).filter((r) => String(r.p || '').toUpperCase() === id && files.has(r.f)).map((r) => r.f));
    if (found.size !== 1) return null;
    const target = 'f:' + [...found][0];
    return options.find((o) => o.target === target) || null;
  }

  // top copybooks, datasets/stores, and programs/jobs ranked by blast radius
  // for the Impact view's empty state (computed lazily once)
  let starterCache = null;
  function highestBlastRadius() {
    if (starterCache) return starterCache;
    const routeCounts = new Map();
    for (const r of G.routes || []) {
      if (r.f) routeCounts.set(r.f, (routeCounts.get(r.f) || 0) + 1);
    }
    const rank = (candidates, limit = 6) => {
      const top = candidates
        .filter((c) => c.score > 0)
        .sort((a, b) => (b.score - a.score) || a.name.localeCompare(b.name))
        .slice(0, 12);
      const scored = [];
      for (const c of top) {
        const res = impactOf(c.target);
        if (res && res.total > 0) {
          scored.push({ target: c.target, name: c.name, note: c.note, total: res.total, title: c.title });
        }
      }
      scored.sort((a, b) => (b.total - a.total) || a.name.localeCompare(b.name));
      return scored.slice(0, limit);
    };
    const copyCandidates = [];
    const progCandidates = [];
    for (const f of G.files || []) {
      if (COPIED_KINDS.includes(f.kind)) {
        copyCandidates.push({
          target: 'f:' + f.p,
          name: f.name,
          note: f.kind,
          title: f.p,
          score: includers.get(f.p)?.size || 0,
        });
      } else if (['program', 'job', 'proc'].includes(f.kind)) {
        const isRunner = ['job', 'proc'].includes(f.kind);
        const score = (callers.get(f.p)?.size || 0)
          + (changes.get(f.p)?.size || 0)
          + (routeCounts.get(f.p) || 0)
          + (isRunner ? (callees.get(f.p)?.size || 0) : 0);
        progCandidates.push({
          target: 'f:' + f.p,
          name: f.name,
          note: f.kind,
          title: f.p,
          score,
        });
      }
    }
    const storeCandidates = crud.stores.map((s, i) => ({
      target: i,
      name: s.name,
      note: s.kind.replace('_', ' '),
      title: `${s.name} (${storeTypeLabel(s) || s.kind.replace('_', ' ')})`,
      score: (writers.get(i)?.size || 0) + (readers.get(i)?.size || 0),
    }));
    starterCache = [
      { key: 'copybooks', title: 'Copybooks & Maps', subtitle: 'Most widely copied — click to trace', items: rank(copyCandidates) },
      { key: 'stores', title: 'Datasets & Stores', subtitle: 'Most read and updated — click to trace', items: rank(storeCandidates) },
      { key: 'programs', title: 'Programs & Jobs', subtitle: 'Highest downstream reach — click to trace', items: rank(progCandidates) },
    ].filter((sec) => sec.items.length > 0);
    return starterCache;
  }

  function impactPickerOptions(options, query) {
    const q = String(query || '').trim().toUpperCase();
    if (!q) {
      return options.slice(0, MAX_PICKER_OPTIONS)
        .map((o) => `<option value="${SC.hk(o.label)}"></option>`)
        .join('');
    }
    const prefix = [];
    const rest = [];
    for (const o of options) {
      const name = String(o.name || '').toUpperCase();
      const label = o.label.toUpperCase();
      if (name.startsWith(q) || label.startsWith(q)) {
        prefix.push(o);
        if (prefix.length >= MAX_PICKER_OPTIONS) break;
      } else if (label.includes(q) && rest.length < MAX_PICKER_OPTIONS) {
        rest.push(o);
      }
    }
    return [...prefix, ...rest].slice(0, MAX_PICKER_OPTIONS)
      .map((o) => `<option value="${SC.hk(o.label)}"></option>`)
      .join('');
  }

  function hasCodeViewer() {
    if (window.FLOORPLAN_FEATURES && typeof window.FLOORPLAN_FEATURES.codeViewer === 'boolean') {
      return window.FLOORPLAN_FEATURES.codeViewer;
    }
    return typeof window.ZL_OPEN_CODE === 'function';
  }

  function renderImpact(main, api) {
    const showCode = hasCodeViewer();
    const options = choices();
    const optionByTarget = new Map(options.map((o) => [o.target, o]));
    const current = optionByTarget.get(impactState.target);
    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Impact of a change</h1>
            <p>Pick a program, copybook, job or store to see what a change to it may reach</p>
          </div>
        </header>
        <div class="zl-impact-pick">
          <div class="zl-search-wrap">
            ${SEARCH_ICON}
            <input id="zl-impact-input" class="zl-search-input" list="zl-impact-list" placeholder="Search program, copybook, job, or store..." value="${SC.hk(current ? current.label : '')}" autocomplete="off" spellcheck="false" aria-label="Pick a program, copybook, job, or store to analyze impact">
          </div>
          <datalist id="zl-impact-list">${impactPickerOptions(options, '')}</datalist>
          ${showCode ? '<button type="button" class="zl-back-btn" id="zl-impact-code" hidden>View source</button>' : ''}
          <button type="button" class="zl-back-btn" id="zl-impact-map" hidden>Show on map</button>
          <button type="button" class="zl-back-btn" id="zl-impact-clear" hidden>Clear</button>
        </div>
        <div id="zl-impact-out"></div>
      </div>`;
    const out = main.querySelector('#zl-impact-out');
    const codeBtn = main.querySelector('#zl-impact-code');
    const mapBtn = main.querySelector('#zl-impact-map');
    const clearBtn = main.querySelector('#zl-impact-clear');
    const input = main.querySelector('#zl-impact-input');
    const listEl = main.querySelector('#zl-impact-list');
    const syncList = (query) => {
      if (listEl) listEl.innerHTML = impactPickerOptions(options, query);
    };
    const resolveCodeTarget = (ref) => {
      if (!ref || typeof ref !== 'string') return null;
      if (ref.startsWith('f:')) return { path: ref.slice(2), line: 1 };
      if (ref.startsWith('r:')) {
        const r = (G.routes || [])[+ref.slice(2)];
        if (r && r.f) return { path: r.f, line: r.l || 1 };
      }
      return null;
    };
    function draw() {
      const showCodeNow = hasCodeViewer();
      const pick = optionByTarget.get(impactState.target);
      const result = pick ? impactOf(pick.target) : null;
      const targetCode = (showCodeNow && result?.target?.ref) ? resolveCodeTarget(result.target.ref) : null;
      if (codeBtn) {
        codeBtn.hidden = !targetCode;
        codeBtn.onclick = targetCode ? () => {
          const openCode = api?.openCode || window.ZL_OPEN_CODE;
          openCode?.(targetCode.path, { line: targetCode.line, label: result.target.name, context: `Impact target · ${result.target.name}`, triggerEl: codeBtn });
        } : null;
      }
      mapBtn.hidden = !result || !result.total || !collectMapItems(result).items.length;
      clearBtn.hidden = !pick && !String(input.value || '').trim();
      if (!result) {
        const starters = highestBlastRadius();
        const starterHtml = starters.length
          ? `<div class="zl-impact-section-hdr"><h2>Highest blast radius</h2><span>Click any item to see what a change reaches</span></div>
             <div class="zl-impact-groups">${starters.map((sec) => `<section class="zl-impact-group"><h2>${h(sec.title)}</h2><p>${h(sec.subtitle)}</p>${sec.items.map((it) => {
               const attr = typeof it.target === 'number' ? `data-pick-store="${it.target}"` : `data-pick-member="${SC.hk(it.target)}"`;
               return `<button type="button" class="zl-impact-item" ${attr} title="${SC.hk(it.title)}"><span>${h(it.name)}</span><span class="zl-impact-count-pill">${it.total} ${it.total === 1 ? 'item' : 'items'}</span></button>`;
             }).join('')}</section>`).join('')}</div>`
          : '';
        out.innerHTML = `<p class="zl-cell-muted" style="margin-top:14px">Callers, the jobs and transactions that run them, the data it changes and who reads that next. Only what the scan resolved: dynamic calls it could not follow are not counted.</p>${starterHtml}`;
        out.querySelectorAll('[data-pick-member], [data-pick-store]').forEach((el) => {
          el.addEventListener('click', () => {
            const target = 'pickStore' in el.dataset ? +el.dataset.pickStore : el.dataset.pickMember;
            impactState.target = target;
            const chosen = optionByTarget.get(target);
            if (chosen) input.value = chosen.label;
            syncList('');
            draw();
          });
        });
        return;
      }
      if (!result.total) {
        out.innerHTML = `<p class="zl-impact-summary" style="margin-top:16px">Nothing on the map depends on <b class="zl-impact-target">${breakDots(result.target.name)}</b>.</p>`;
        return;
      }
      out.innerHTML = `<p class="zl-impact-summary" style="margin-top:16px">A change to <b class="zl-impact-target">${breakDots(result.target.name)}</b> may reach ${result.total} ${result.total === 1 ? 'item' : 'items'}.</p>
        <div class="zl-impact-groups">${result.groups.map((g) => `<section class="zl-impact-group"><h2>${h(g.label)}</h2><p>${g.total}${g.total > g.items.length ? `, the first ${g.items.length} listed` : ''}</p>
          ${g.items.map((it) => {
            const ct = showCodeNow ? resolveCodeTarget(it.ref) : null;
            const mainItem = it.ref && SC.exists(it.ref)
              ? `<button type="button" class="zl-impact-item" data-ref="${SC.hk(it.ref)}" title="${SC.hk(it.ref || it.name)}"><span>${h(it.name)}</span><span>${h(it.note.replace('_', ' '))}</span></button>`
              : `<div class="zl-impact-item zl-impact-item-static" title="${SC.hk(it.ref || it.name)}"><span>${h(it.name)}</span><span>${h(it.note.replace('_', ' '))}</span></div>`;
            if (!ct) return mainItem;
            return `<div class="zl-impact-row">${mainItem}<button type="button" class="zl-impact-code-btn" data-impact-code="${SC.hk(ct.path)}" data-impact-line="${SC.hk(String(ct.line))}" data-impact-label="${SC.hk(it.name)}" data-impact-ctx="${SC.hk(`Impact · ${g.label} · ${it.name}`)}" title="View source of ${SC.hk(it.name)}" aria-label="View source of ${SC.hk(it.name)}">${CODE_ICON}</button></div>`;
          }).join('')}</section>`).join('')}</div>`;
      out.querySelectorAll('[data-ref]').forEach((el) => el.addEventListener('click', () => api.openInMap(el.dataset.ref)));
      if (showCodeNow) {
        out.querySelectorAll('[data-impact-code]').forEach((el) => el.addEventListener('click', (ev) => {
          ev.preventDefault();
          ev.stopPropagation();
          const openCode = api?.openCode || window.ZL_OPEN_CODE;
          openCode?.(el.dataset.impactCode, {
            line: +el.dataset.impactLine || 1,
            label: el.dataset.impactLabel || '',
            context: el.dataset.impactCtx || '',
            triggerEl: el,
          });
        }));
      }
      mapBtn.onclick = () => showOnMap(result, () => api.setView('map', { skipFit: true }));
    }
    const commitInput = () => {
      picker.cancel();
      const trimmed = String(input.value || '').trim();
      const pick = pickOption(options, input.value);
      // no match, or a name several items share: drop the last answer
      impactState.target = pick ? pick.target : null;
      draw();
      if (!pick && trimmed) {
        out.innerHTML = `<p class="zl-impact-summary" style="margin-top:16px">No single item is named ${breakDots(trimmed)}: pick one from the list.</p>`;
      }
    };
    const picker = bindPicker(input, {
      delay: 100,
      preventEnterDefault: true,
      onInput: (val) => {
        const trimmed = String(val || '').trim();
        clearBtn.hidden = !optionByTarget.get(impactState.target) && !trimmed;
        if (!trimmed) {
          impactState.target = null;
          draw();
          syncList('');
          return false;
        }
        return true;
      },
      canInstantCommit: (val) => Boolean(pickOption(options, val)),
      onCommit: () => {
        commitInput();
      },
      onFilter: (val) => {
        syncList(val);
      },
    });
    clearBtn?.addEventListener('click', () => {
      picker.cancel();
      impactState.target = null;
      input.value = '';
      syncList('');
      draw();
      input.focus?.();
    });
    draw();
  }

  Object.assign(C, {
    impactState,
    MAX_PICKER_OPTIONS,
    choices,
    pickOption,
    routeOption,
    highestBlastRadius,
    impactPickerOptions,
    renderImpact,
  });

  window.ZL_EXTRA_VIEWS = Object.assign(window.ZL_EXTRA_VIEWS || {}, { crud: renderCrud, impact: renderImpact });
  window.ZL_OPEN_IMPACT = (target) => {
    impactState.target = canon(target);
    window.ZL_SHOW_VIEW?.('impact');
  };
  window.ZL_OPEN_CRUD = (query) => {
    const cs = C.crudState;
    if (cs) {
      cs.query = String(query || '');
      cs.kind = 'all';
      cs.rows = 'all';
      cs.risk = 'all';
      cs.rowPage = 1;
      cs.colPage = 1;
    }
    window.ZL_SHOW_VIEW?.('crud');
  };
  // the shell drew its first view before this file ran: draw ours if asked for
  const first = typeof location !== 'undefined' && location.hash
    ? location.hash.match(/(?:^#|[?&])view=(crud|impact)(?:&|$)/)
    : null;
  if (first) window.ZL_SHOW_VIEW?.(first[1], { force: true, fromHash: true, preserveCode: true });
  window.ZL_IMPACT = impactOf;
})();
