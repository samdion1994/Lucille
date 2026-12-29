// lucille: Domains grid view.
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;
  const {
    h,
    hk,
    projectName,
    files,
    nodes,
    uniqueFlows,
    searchBoxHtml,
    bindSearchBox,
    openInMap,
  } = S;

  // ---------- View: Domains ----------
  function renderDomains() {
    const main = S.main;
    if (!main) return;
    const areaNodes = nodes.filter((n) => n.id && n.id.startsWith('area.'));
    const domainNodes = areaNodes.length
      ? areaNodes
      : nodes.filter((n) => !n.parent && n.id && !n.id.startsWith('ext.'));

    // Map each domain id -> Set of member refs (`f:<path>` and `n:<childId>`)
    const domainMembers = new Map();
    const addMember = (domId, ref) => {
      if (!domId) return;
      if (!domainMembers.has(domId)) domainMembers.set(domId, new Set());
      domainMembers.get(domId).add(ref);
    };
    const nodeParent = new Map(nodes.map((n) => [n.id, n.parent || '']));
    const rootDomain = (id) => {
      let cur = id;
      let guard = 0;
      while (cur && nodeParent.get(cur) && guard++ < 8) cur = nodeParent.get(cur);
      return cur;
    };
    for (const n of nodes) {
      if (n.parent) addMember(rootDomain(n.id), 'n:' + n.id);
    }
    const childCount = new Map();
    for (const f of files) {
      const top = rootDomain(f.n || f.parent || '');
      childCount.set(top, (childCount.get(top) || 0) + 1);
      addMember(top, 'f:' + f.p);
    }

    const items = domainNodes.map((n) => {
      const memberSet = domainMembers.get(n.id) || new Set();
      const members = (n.stats && typeof n.stats.files === 'number')
        ? n.stats.files
        : nodes.filter((c) => c.parent === n.id).length + (childCount.get(n.id) || 0);
      const loc = (n.stats && typeof n.stats.loc === 'number') ? n.stats.loc : 0;
      const nFlows = uniqueFlows.filter((fl) => (fl.steps || []).some((s) => s.ref === 'n:' + n.id || memberSet.has(s.ref))).length;
      return {
        id: n.id,
        label: n.label || n.id,
        desc: n.summary || n.d || n.description || 'Business area in ' + projectName,
        members,
        loc,
        flows: nFlows,
      };
    });

    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Domains</h1>
            <p id="zl-domain-sub">Business areas across ${h(projectName)} · Showing ${items.length} of ${items.length} domains</p>
          </div>
          ${searchBoxHtml('zl-domain-filter', 'Search domains or summaries...')}
        </header>
        <section class="zl-domain-grid" id="zl-domain-grid">
          ${items.map((it) => {
            const parts = [`${it.members} ${it.members === 1 ? 'member' : 'members'}`];
            if (it.loc) parts.push(`${it.loc.toLocaleString()} LOC`);
            if (it.flows) parts.push(`${it.flows} ${it.flows === 1 ? 'flow' : 'flows'}`);
            return `
            <button type="button" class="zl-domain-card" data-id="${hk(it.id)}" data-search="${hk((it.label + ' ' + it.desc).toLowerCase())}" title="Click to open ${hk(it.label)} in the map">
              <div>
                <div style="display:flex;justify-content:space-between;align-items:baseline;gap:8px;">
                  <h2>${h(it.label)}</h2>
                  <span class="zl-hover-hint" style="flex-shrink:0;margin-left:0;">Map →</span>
                </div>
                <p title="${hk(it.desc)}">${h(it.desc)}</p>
              </div>
              <span class="zl-domain-meta">${parts.map((pt, idx) => `<span class="zl-meta-part">${idx ? '· ' : ''}${h(pt)}</span>`).join('')}</span>
            </button>
          `;
          }).join('')}
        </section>
        <div class="zl-empty" id="zl-domain-empty" hidden>
          <div>No domains match your filter.</div>
          <button type="button" class="zl-back-btn" id="zl-domain-reset" style="margin-top:12px;">Clear filter</button>
        </div>
      </div>
    `;
    const cards = Array.from(main.querySelectorAll('.zl-domain-card'));
    const empty = document.getElementById('zl-domain-empty');
    const sub = document.getElementById('zl-domain-sub');
    const apply = (q) => {
      const needle = q.trim().toLowerCase();
      let shown = 0;
      for (const c of cards) {
        const hit = !needle || (c.dataset.search || '').includes(needle);
        c.style.display = hit ? '' : 'none';
        if (hit) shown++;
      }
      empty.hidden = shown > 0;
      if (sub) sub.textContent = `Business areas across ${projectName} · Showing ${shown} of ${items.length} domains`;
    };
    bindSearchBox('zl-domain-filter', apply);
    document.getElementById('zl-domain-reset')?.addEventListener('click', () => {
      const inp = document.getElementById('zl-domain-filter');
      if (inp) { inp.value = ''; inp.dispatchEvent(new Event('input')); inp.focus(); }
    });
    cards.forEach((c) => c.addEventListener('click', () => openInMap('n:' + c.dataset.id)));
  }

  S.registerView('domains', renderDomains);
})();
