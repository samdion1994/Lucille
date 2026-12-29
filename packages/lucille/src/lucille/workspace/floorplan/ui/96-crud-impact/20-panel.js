// lucille: CRUD and Impact map inspector panel section ("Data it touches" and
// "If this changes").
(() => {
  'use strict';
  const C = window.ZL_CRUD;
  if (!C) return;
  const {
    SC,
    h,
    crud,
    LETTERS,
    validLetters,
    rowsOf,
    colsOf,
    dispAt,
    memberIndex,
    canon,
    impactOf,
    collectMapItems,
    showOnMap,
  } = C;

  const onActivateKey = (el, fn, opts) => {
    if (window.ZL_UTIL?.onActivateKey) {
      window.ZL_UTIL.onActivateKey(el, fn, opts);
      return;
    }
    el.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        if (opts?.stopPropagation) e.stopPropagation();
        fn(e);
      }
    });
  };

  // ---------- panel sections on the map ----------
  const letterChips = (letters) => validLetters(letters)
    .map((x) => `<span class="zl-crud-l zl-crud-${SC.hk(x)}" title="${SC.hk(LETTERS[x])}">${h(x)}</span>`)
    .join('');

  const useLoc = ([step, dd, , , line]) => {
    const where = step && dd ? `${step}.${dd}` : (step || dd || '');
    return where + (line ? `${where ? ' ' : ''}(line ${line})` : '');
  };

  function dispChips(uses, max = Infinity) {
    const groups = [];
    const byKey = new Map();
    for (const u of uses) {
      const [, , coded, effective] = u;
      const text = coded || effective;
      if (!text) continue;
      const isDefault = !coded;
      const key = (isDefault ? 'd:' : 'c:') + text;
      let g = byKey.get(key);
      if (!g) {
        g = { text, isDefault, effective, locs: [] };
        byKey.set(key, g);
        groups.push(g);
      }
      const loc = useLoc(u);
      if (loc) g.locs.push(loc);
    }
    const shown = groups.slice(0, max).map((g) => {
      const parts = [];
      if (g.locs.length) parts.push(g.locs.join(', '));
      if (g.isDefault) parts.push('no DISP coded: the JCL default');
      else if (g.effective && g.effective !== g.text) parts.push(`effective ${g.effective}`);
      const cls = g.isDefault ? 'zl-disp zl-disp-default' : 'zl-disp';
      return `<span class="${cls}" title="${SC.hk(parts.join(' — '))}">${h(g.text)}</span>`;
    });
    if (groups.length > max) {
      shown.push(`<span class="zl-disp-more" title="${SC.hk(groups.slice(max).map((g) => g.text).join(', '))}">+${groups.length - max}</span>`);
    }
    return shown.join('');
  }

  function chipsFor(m, s, letters, max = Infinity) {
    if (['job', 'proc'].includes(crud.members[m]?.kind)) {
      const uses = dispAt.get(m + ',' + s) || [];
      if (uses.length) return dispChips(uses, max);
    }
    return letterChips(letters);
  }

  function crudRows(id) {
    if (memberIndex.has(id)) {
      const m = memberIndex.get(id);
      return (rowsOf.get(m) || []).map(([, s, letters]) => ({ m, s, ref: crud.stores[s].ref, name: crud.stores[s].name, letters }));
    }
    const store = canon(id);
    if (typeof store === 'number') {
      return (colsOf.get(store) || []).map(([m, , letters]) => ({ m, s: store, ref: crud.members[m].ref, name: crud.members[m].name, letters }));
    }
    return [];
  }

  Object.assign(C, { letterChips, dispChips, chipsFor, crudRows });

  SC.addPanelSection('item', (id) => {
    if (typeof id !== 'string') return null;
    const rows = crudRows(id);
    const reach = impactOf(id);
    if (!rows.length && (!reach || !reach.total)) return null;
    const list = rows.slice(0, 30).map((r) => {
      const inner = `<span class="rt"><div class="rn">${h(r.name)}</div></span><span class="zl-crud-chips">${chipsFor(r.m, r.s, r.letters)}</span>`;
      return r.ref && SC.exists(r.ref)
        ? `<a class="row" data-go="${SC.hk(r.ref)}" tabindex="0" role="link">${inner}</a>`
        : `<div class="row" style="cursor:default">${inner}</div>`;
    }).join('');
    const counts = reach ? reach.groups.map((g) => `<div><b>${g.total}</b><span>${h(g.label.split(',')[0].toLowerCase())}</span></div>`).slice(0, 4).join('') : '';
    const canShowOnMap = Boolean(reach && reach.total && collectMapItems(reach).items.length > 0);
    return {
      html: `${rows.length ? `<div class="sec"><h3>Data it touches</h3><div class="list">${list}</div>${rows.length > 30 ? `<p class="pd">and ${rows.length - 30} more in the CRUD matrix</p>` : ''}</div>` : ''}
        ${reach && reach.total ? `<div class="sec"><h3>If this changes</h3><div class="stats">${counts}</div>
          <div class="actions" style="margin-top:10px">${canShowOnMap ? '<button type="button" class="btn soft" data-zl-impact-map>Show on map</button>' : ''}<button type="button" class="btn soft" data-zl-impact-page>All of it</button></div></div>` : ''}`,
      bind: (el) => {
        if (!el) return;
        // viewer.html already binds click -> reveal() on every [data-go]; only wire keyboard activation
        el.querySelectorAll('[data-go]').forEach((a) => {
          onActivateKey(a, (e) => {
            e.stopImmediatePropagation?.();
            SC.reveal(a.dataset.go);
          });
        });
        el.querySelector('[data-zl-impact-map]')?.addEventListener('click', () => showOnMap(reach));
        el.querySelector('[data-zl-impact-page]')?.addEventListener('click', () => {
          const state = C.impactState || (C.impactState = { target: '' });
          state.target = canon(id);
          window.ZL_SHOW_VIEW?.('impact');
        });
      },
    };
  });
})();
