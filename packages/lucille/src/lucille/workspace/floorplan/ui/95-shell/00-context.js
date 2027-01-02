// lucille: Stitch shell shared context, graph data accessors, UI helpers, and
// view registry exposed on window.ZL_SHELL (zero DOM side effects on load).
(() => {
  'use strict';

  const SC = window.Floorplan;
  if (!SC) return;
  const G = SC.graph || {};
  const { h, hk } = SC;
  const SERVER = window.FLOORPLAN_SERVER;
  const UTIL = window.ZL_UTIL || {};
  const PAGE_SIZE = 10;
  const projectName = G.project?.name || 'Codebase';

  // ---------- Inline SVG icons (CSP-safe, no external font CDN) ----------
  const ICONS = {
    chevron_left: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m15 18-6-6 6-6"/></svg>',
    chevron_right: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 18 6-6-6-6"/></svg>',
    domain: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/></svg>',
    terminal: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>',
    folder_open: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14c0 1.66 4.03 3 9 3s9-1.34 9-3V5"/><path d="M3 12c0 1.66 4.03 3 9 3s9-1.34 9-3"/></svg>',
    swap_horiz: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M16 3l4 4-4 4"/><path d="M20 7H4"/><path d="M8 21l-4-4 4-4"/><path d="M4 17h16"/></svg>',
    layers: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 12 12 17 22 12"/><polyline points="2 17 12 22 22 17"/></svg>',
    monitoring: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3v18h18"/><path d="m7 14 4-4 4 3 5-6"/></svg>',
    screens: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8"/><path d="M12 17v4"/></svg>',
    flask: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M9 3h6"/><path d="M10 3v6l-5 9a2 2 0 0 0 1.7 3h10.6a2 2 0 0 0 1.7-3l-5-9V3"/><path d="M8.5 14h7"/></svg>',
    arrow_forward: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14"/><path d="m12 5 7 7-7 7"/></svg>',
    arrow_upward: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5"/><path d="m5 12 7-7 7 7"/></svg>',
    search: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>',
    export_ico: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>',
    sort: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="m7 15 5 5 5-5"/><path d="m7 9 5-5 5 5"/></svg>',
    map: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polygon points="3 6 9 3 15 6 21 3 21 18 15 21 9 18 3 21"/><line x1="9" y1="3" x2="9" y2="18"/><line x1="15" y1="6" x2="15" y2="21"/></svg>',
    code: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>',
    lineage: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="5" cy="6" r="2.5"/><circle cx="5" cy="18" r="2.5"/><circle cx="19" cy="12" r="2.5"/><path d="M7.5 6h4a3 3 0 0 1 3 3v3h2"/><path d="M7.5 18h4a3 3 0 0 0 3-3v-3"/></svg>',
    table_grid: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><line x1="3" y1="9" x2="21" y2="9"/><line x1="3" y1="15" x2="21" y2="15"/><line x1="9" y1="9" x2="9" y2="21"/><line x1="15" y1="9" x2="15" y2="21"/></svg>',
    impact: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1.5" fill="currentColor" stroke="none"/></svg>',
    refresh: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/></svg>',
    help: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M9.2 9a2.8 2.8 0 0 1 5.4 1c0 1.8-2.6 2.3-2.6 4"/><circle cx="12" cy="17.2" r="0.9" fill="currentColor" stroke="none"/></svg>',
    keyboard: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="5" width="20" height="14" rx="2"/><line x1="6" y1="9" x2="6.01" y2="9"/><line x1="10" y1="9" x2="10.01" y2="9"/><line x1="14" y1="9" x2="14.01" y2="9"/><line x1="18" y1="9" x2="18.01" y2="9"/><line x1="6" y1="13" x2="6.01" y2="13"/><line x1="18" y1="13" x2="18.01" y2="13"/><line x1="8" y1="15" x2="16" y2="15"/></svg>',
    sparkles: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="m12 3 1.9 4.6L18.5 9.5l-4.6 1.9L12 16l-1.9-4.6L5.5 9.5l4.6-1.9L12 3z"/><path d="m19 15 .9 2.1 2.1.9-2.1.9L19 21l-.9-2.1-2.1-.9 2.1-.9L19 15z"/></svg>',
    home: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="m3 10.5 9-7.5 9 7.5"/><path d="M5 9.5V20a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V9.5"/></svg>',
    sidebar: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><line x1="9" y1="4" x2="9" y2="20"/></svg>',
  };

  // ---------- Graph Data Caches & Accessors ----------
  const files = G.files || [];
  const nodes = G.nodes || [];
  const links = G.links || [];
  let linksBySource = null;
  function linksFrom(id) {
    if (!linksBySource) {
      linksBySource = new Map();
      for (const l of links) {
        if (!l.a) continue;
        const list = linksBySource.get(l.a);
        if (list) list.push(l);
        else linksBySource.set(l.a, [l]);
      }
    }
    return linksBySource.get(id) || [];
  }

  const routes = G.routes || [];
  const flows = [...(G.flows || []), ...(G.more_flows || [])];
  const datasets = G.datasets || [];
  const screens = G.screens || [];
  const codeMap = G.code || {};

  const flowById = new Map();
  for (const f of flows) if (f && f.id && !flowById.has(f.id)) flowById.set(f.id, f);
  const uniqueFlows = [...flowById.values()];

  function getDeduplicatedBatchFlows() {
    const byKey = new Map();
    for (const f of uniqueFlows) {
      if (!/^(job\.|chain\.|all\.job\.)/.test(f.id)) continue;
      const isChain = f.id.startsWith('chain.');
      const norm = f.id.replace(/^(all\.)?(job|chain)\./, '');
      const key = (isChain ? 'chain:' : 'job:') + norm;
      const prev = byKey.get(key);
      if (!prev || (f.steps?.length || 0) > (prev.steps?.length || 0)) {
        byKey.set(key, f);
      }
    }
    return [...byKey.values()];
  }

  function resourceItems() {
    const items = [];
    const devres = G.devres || [];
    for (const d of datasets) {
      const kind = d.kind || 'DATASET';
      const firstL = d.layouts?.[0];
      const layout = (firstL?.source?.path || '').split('/').pop() || firstL?.records?.[0]?.name || '—';
      const rCount = (d.readers || []).length;
      const wCount = (d.writers || []).length;
      items.push({
        id: 'n:' + (nodes.find((n) => n.dataset === d.name)?.id || ''),
        name: d.name,
        type: kind.toUpperCase().includes('DB2') ? 'DB2' : kind.toUpperCase().includes('IMS') ? 'IMS' : (d.cics_files?.length || kind.toUpperCase().includes('CICS')) ? 'CICS' : 'VSAM',
        badge: d.cics_files?.length ? `CICS ${d.cics_files.join(', ')}` : kind,
        layout,
        usage: `${rCount} ${rCount === 1 ? 'reader' : 'readers'} · ${wCount} ${wCount === 1 ? 'writer' : 'writers'}`,
        score: rCount + wCount,
        dataset: d,
      });
    }
    for (const dr of devres) {
      const isDb2 = dr.kind === 'db2_table';
      const isIms = dr.kind === 'ims_segment';
      if (!isDb2 && !isIms) continue;
      const src = (dr.file || '').split('/').pop() || '—';
      const colCount = dr.schema?.columns?.length || dr.schema?.fields?.length || 0;
      items.push({
        id: `n:dr.${dr.kind}.${dr.name}`,
        name: dr.name,
        type: isDb2 ? 'DB2' : 'IMS',
        badge: isDb2 ? 'DB2 TABLE' : 'IMS SEGMENT',
        layout: src,
        usage: colCount ? `${colCount} fields` : (dr.summary || 'Schema'),
        score: colCount || 1,
        devres: dr,
      });
    }
    for (const n of nodes) {
      if (n.id?.startsWith('ext.db2.') || n.id?.startsWith('ext.ims.')) {
        const dup = items.some((x) => x.name === n.label
          || x.id === 'n:' + n.id
          || (x.devres && (x.devres.name === n.label || x.devres.schema?.database === n.label)));
        if (dup) continue;
        const isDb2 = n.id.startsWith('ext.db2.');
        items.push({
          id: 'n:' + n.id,
          name: n.label || n.id,
          type: isDb2 ? 'DB2' : 'IMS',
          badge: isDb2 ? 'DB2 TABLE' : 'IMS DB',
          layout: '—',
          usage: n.d || n.summary || 'External data store',
          score: 1,
        });
      }
    }
    return items;
  }

  // ---------- Shared UI Helpers ----------
  async function parseJsonResponse(res) {
    if (typeof UTIL.parseJsonResponse === 'function') return UTIL.parseJsonResponse(res);
    const text = await res.text();
    let data = null;
    if (text) {
      try { data = JSON.parse(text); } catch { /* non-JSON body */ }
    }
    return { ok: res.ok, status: res.status, data, text };
  }

  function searchBoxHtml(id, placeholder, initialValue = '') {
    return `<div class="zl-search-wrap">
      ${ICONS.search}
      <input id="${hk(id)}" class="zl-search-input" type="text" placeholder="${hk(placeholder)}" value="${hk(initialValue)}" autocomplete="off" aria-label="${hk(placeholder)}">
      <span class="zl-search-kbd" id="${hk(id)}-kbd" ${initialValue ? 'hidden' : ''}>/</span>
      <button type="button" class="zl-search-clear" id="${hk(id)}-clear" aria-label="Clear search" title="Clear search" ${initialValue ? '' : 'hidden'}>×</button>
    </div>`;
  }

  const LANG_ACRONYMS = new Set(['COBOL', 'JCL', 'BMS', 'ASM', 'HLASM', 'REXX', 'PL/I', 'PLI', 'MFS', 'DDL', 'DBD', 'PSB', 'CSD', 'SQL', 'DB2', 'IMS', 'CICS', 'MQ', 'VSAM', 'PROC']);
  function formatLangLabel(code, plural = false) {
    const up = String(code || '').toUpperCase();
    if (!up) return 'Other';
    if (up === 'ALL') return 'All';
    if (up === 'COPYBOOK') return plural ? 'Copybooks' : 'Copybook';
    if (up === 'DEFINITION') return plural ? 'Definitions' : 'Definition';
    if (up === 'OTHER') return 'Other';
    if (LANG_ACRONYMS.has(up)) return up;
    return up.charAt(0) + up.slice(1).toLowerCase();
  }

  // One page of a long list (CRUD matrix, Data Lineage): which slice to draw.
  function pageOf(total, page, size) {
    const pages = Math.max(1, Math.ceil(total / size));
    const p = Math.min(Math.max(1, Math.floor(page) || 1), pages);
    return { page: p, pages, start: (p - 1) * size, end: Math.min(total, p * size) };
  }

  // The bar that moves through those pages; nothing when one page holds all.
  function pagerHtml(id, pg, total, noun) {
    if (pg.pages <= 1) return '';
    const btn = (to, label, aria, off) => `<button type="button" data-page-to="${to}" aria-label="${hk(aria)}" ${off ? 'disabled' : ''}>${label}</button>`;
    return `<div class="zl-pager" id="${hk(id)}">
      <span>${(pg.start + 1).toLocaleString()}–${pg.end.toLocaleString()} of ${total.toLocaleString()} ${h(noun)}</span>
      <div class="zl-pager-btns">
        ${btn(1, '«', 'First page', pg.page === 1)}${btn(pg.page - 1, '← Prev', 'Previous page', pg.page === 1)}
        <span>Page ${pg.page.toLocaleString()} of ${pg.pages.toLocaleString()}</span>
        ${btn(pg.page + 1, 'Next →', 'Next page', pg.page === pg.pages)}${btn(pg.pages, '»', 'Last page', pg.page === pg.pages)}
      </div>
    </div>`;
  }

  function bindPager(root, id, onPage) {
    root.querySelectorAll(`#${id} [data-page-to]`).forEach((b) => b.addEventListener('click', () => onPage(+b.dataset.pageTo)));
  }

  function bindSearchBox(id, onChange, delay = 0) {
    const input = document.getElementById(id);
    const kbd = document.getElementById(id + '-kbd');
    const clearBtn = document.getElementById(id + '-clear');
    if (!input) return;
    const syncChrome = () => {
      const hasVal = input.value.length > 0;
      if (kbd) kbd.hidden = hasVal;
      if (clearBtn) clearBtn.hidden = !hasVal;
    };
    let timer = null;
    input.addEventListener('input', () => {
      syncChrome();
      clearTimeout(timer);
      if (delay > 0) timer = setTimeout(() => { if (input.isConnected) onChange(input.value); }, delay);
      else onChange(input.value);
    });
    if (clearBtn) {
      clearBtn.addEventListener('click', () => {
        clearTimeout(timer);
        input.value = '';
        syncChrome();
        onChange('');
        input.focus();
      });
    }
    syncChrome();
  }

  function updateSortHeaders(container, sortKey, sortDir) {
    container.querySelectorAll('.zl-sort-btn').forEach((b) => {
      const k = b.dataset.sort;
      const active = k === sortKey;
      b.classList.toggle('active', active);
      b.setAttribute('aria-sort', active ? (sortDir === 'asc' ? 'ascending' : 'descending') : 'none');
      const label = b.querySelector('span')?.textContent || b.textContent.trim();
      b.innerHTML = `<span>${h(label)}</span>${active ? `<span class="zl-sort-arrow">${sortDir === 'asc' ? '↑' : '↓'}</span>` : ICONS.sort}`;
    });
  }

  function bindRowActivation(container, selector, onActivate) {
    container.querySelectorAll(selector).forEach((el) => {
      el.addEventListener('click', (ev) => {
        const nested = ev.target.closest('button, a, input, select, [data-stop-row]');
        if (nested && nested !== el) return;
        onActivate(el, ev);
      });
      if (typeof UTIL.onActivateKey === 'function') {
        UTIL.onActivateKey(el, (ev) => onActivate(el, ev), { ignoreNested: true });
      } else {
        el.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter' || ev.key === ' ') {
            const nested = ev.target.closest('button, a, input, select, [data-stop-row]');
            if (nested && nested !== el) return;
            ev.preventDefault();
            onActivate(el, ev);
          }
        });
      }
    });
  }

  async function copyText(text, btn) {
    let ok = false;
    try {
      if (SC.copy) ok = await SC.copy(text);
      else if (navigator.clipboard?.writeText) { await navigator.clipboard.writeText(text); ok = true; }
    } catch { /* ignore */ }
    if (ok && btn) {
      const prev = btn.textContent;
      btn.textContent = 'Copied';
      setTimeout(() => { btn.textContent = prev; }, 1400);
    }
  }

  function editorHref(relPath, line = 1) {
    if (!relPath || !G.meta?.root) return '';
    const tmpl = window.FLOORPLAN_SERVER?.editor || G.meta?.editor || 'vscode://file/{path}:{line}';
    const root = String(G.meta.root).replace(/[\\]/g, '/').replace(/[/]+$/, '');
    const clean = String(relPath).replace(/^[\\/]+/, '');
    try {
      const full = encodeURI(root + '/' + clean).replace(/[#?&=+]/g, (c) => '%' + c.charCodeAt(0).toString(16).toUpperCase());
      const at = { path: full, line: String(Math.max(1, Math.floor(Number(line)) || 1)), column: '1' };
      return tmpl.replace(/[{](path|line|column)[}]/g, (_, k) => at[k]);
    } catch {
      return '';
    }
  }

  function hasCodeViewer() {
    if (window.FLOORPLAN_FEATURES && typeof window.FLOORPLAN_FEATURES.codeViewer === 'boolean') {
      return window.FLOORPLAN_FEATURES.codeViewer;
    }
    return typeof window.ZL_OPEN_CODE === 'function';
  }

  function openCode(path, opts = {}) {
    const clean = String(path || '').replace(/^f:/, '').trim();
    if (!clean) return;
    if (hasCodeViewer() && typeof window.ZL_OPEN_CODE === 'function') {
      window.ZL_OPEN_CODE(clean, opts);
      return;
    }
    const url = editorHref(clean, opts.line || 1);
    if (url) location.href = url;
  }

  function hasCodeSearch() {
    return typeof window.ZL_OPEN_CODE_SEARCH === 'function';
  }

  function openCodeSearch(query = '', opts = {}) {
    const q = String(query ?? '');
    const options = opts && typeof opts === 'object' ? opts : {};
    if (typeof window.ZL_OPEN_CODE_SEARCH === 'function') {
      window.ZL_OPEN_CODE_SEARCH(q, options);
      return true;
    }
    if (typeof window.ZL_CODE_SEARCH?.open === 'function') {
      window.ZL_CODE_SEARCH.open(q, options);
      return true;
    }
    SC.toast?.('Code search is not available in this view.');
    return false;
  }

  function highlightInlineCode(text, lang) {
    if (hasCodeViewer() && typeof window.ZL_CODE_VIEWER?.highlightText === 'function') {
      try {
        return window.ZL_CODE_VIEWER.highlightText(String(text ?? ''), lang || '');
      } catch { /* fall back to escaped text */ }
    }
    return h(text ?? '');
  }

  function resourceSourceInfo(item, layoutIdx = 0) {
    if (!item) return null;
    const layouts = item.dataset?.layouts || [];
    const l = layouts[layoutIdx] || layouts.find((x) => x?.source?.path) || null;
    if (l?.source?.path) {
      return {
        path: l.source.path,
        line: l.source.line || 1,
        label: l.source.member || l.source.path.split('/').pop() || item.name,
        ctx: `Copybook · ${l.source.member || item.name}`,
        embeddedText: l.source.text || '',
        embeddedLine: l.source.line || 1,
        kind: 'copybook',
      };
    }
    const dev = item.devres || null;
    const sc = dev?.schema || null;
    const schemaPath = sc?.source || dev?.file || '';
    if (schemaPath) {
      const isDb2 = sc?.kind === 'db2' || item.type === 'DB2';
      return {
        path: schemaPath,
        line: 1,
        label: item.name,
        ctx: `${isDb2 ? 'DB2 DDL' : 'IMS DBD'} · ${item.name}`,
        embeddedText: sc?.text || '',
        embeddedLine: 1,
        kind: 'schema',
      };
    }
    return null;
  }

  function ensureCodeViewerDocked() {
    const cv = window.ZL_CODE_VIEWER;
    if (!cv?.isOpen?.()) return;
    if (window.matchMedia?.('(max-width: 768px)')?.matches) {
      if (typeof cv.close === 'function') {
        try { cv.close(false); return; } catch { /* fall through */ }
      }
      document.getElementById('zl-code-drawer')?.querySelector('[data-act="close"]')?.click();
      return;
    }
    const drawer = document.getElementById('zl-code-drawer');
    if (drawer?.classList.contains('is-fullscreen')) {
      if (typeof cv.setLayout === 'function') {
        try { cv.setLayout('right'); return; } catch { /* fall through */ }
      }
      drawer.querySelector('[data-act="dock-right"]')?.click();
    }
  }

  function openMockOnMap(path, opts = {}) {
    const clean = String(path || '').replace(/^f:/, '').trim();
    if (!clean) return false;
    ensureCodeViewerDocked();
    const id = 'f:' + clean;
    if (document.body.classList.contains('zl-shell-active')) {
      shell.setView?.('map', { skipPush: true, skipFit: true });
    }
    try { SC.stopFlow?.(); } catch { /* ignore */ }
    if (typeof window.FloorplanMocks?.focusProgram === 'function') {
      return window.FloorplanMocks.focusProgram(clean, opts);
    }
    if (SC.exists?.(id)) {
      if (SC.reveal) SC.reveal(id);
      else SC.go?.(id);
      return true;
    }
    return false;
  }

  // One shell argument, for a command the user pastes.
  const shellArg = (p) => (/^[\w./:\\@+-]+$/.test(p) ? p : `"${String(p).replace(/(["$`])/g, '\\$1')}"`);

  // ---------- Map Bridges ----------
  function openInMap(id) {
    const valid = !!(id && SC.exists(id));
    const kids = valid && SC.children ? SC.children(id) : [];
    const hasKids = !!(kids && kids.length > 0);
    const willReveal = valid && !hasKids && !!SC.reveal && id !== 'root';
    const changingContainer = valid && Boolean(SC.state && SC.state.container !== id);
    shell.setView?.('map', valid ? { skipPush: true, skipFit: willReveal || changingContainer } : {});
    try { SC.stopFlow?.(); } catch { /* ignore */ }
    if (!valid) return;
    if (hasKids) SC.go(id);
    else if (SC.reveal) SC.reveal(id);
    else SC.go(id);
  }

  function playInMap(flowId) {
    const hasFlow = !!(flowId && flowById.has(flowId));
    shell.setView?.('map', hasFlow ? { skipPush: true } : {});
    if (flowId) SC.startFlow(flowId);
  }

  function showScreenBehind(s) {
    const raw = (s?.behind || []).filter((b) => SC.exists(b.id));
    if (!raw.length || !SC.showBoard) {
      if (s?.file) openInMap('f:' + s.file);
      return;
    }
    const rank = { part: 0, screen: 1, server: 2, data: 3 };
    const items = raw.slice().sort((a, b) => (rank[a.kind] ?? 9) - (rank[b.kind] ?? 9));
    const steps = items.map((b) => ({ id: b.id, note: b.note }));
    const prog = items.find((b) => b.kind === 'screen');
    const edges = prog ? items.filter((b) => b.kind === 'part').map((b) => ({ a: b.id, b: prog.id, k: 'call', w: 1 })) : [];
    shell.setView?.('map', { skipFit: true });
    try { SC.stopFlow?.(); } catch { /* ignore */ }
    SC.showBoard({
      kind: 'Transaction flow',
      icon: 'tx',
      title: s.name || s.url || 'Screen',
      question: `${s.url || ''} — full flow from screen through programs to stored data`,
      items,
      steps,
      edges,
    });
  }

  const views = {};
  function registerView(name, fn) {
    views[name] = fn;
  }

  const shell = {
    SC,
    G,
    h,
    hk,
    SERVER,
    PAGE_SIZE,
    projectName,
    ICONS,
    LANG_ACRONYMS,
    files,
    nodes,
    links,
    routes,
    flows,
    datasets,
    screens,
    codeMap,
    linksFrom,
    flowById,
    uniqueFlows,
    getDeduplicatedBatchFlows,
    resourceItems,
    parseJsonResponse,
    searchBoxHtml,
    bindSearchBox,
    formatLangLabel,
    pageOf,
    pagerHtml,
    bindPager,
    updateSortHeaders,
    bindRowActivation,
    copyText,
    editorHref,
    hasCodeViewer,
    openCode,
    hasCodeSearch,
    openCodeSearch,
    highlightInlineCode,
    resourceSourceInfo,
    ensureCodeViewerDocked,
    openMockOnMap,
    shellArg,
    openInMap,
    playInMap,
    showScreenBehind,
    views,
    registerView,
    // Populated by sibling 95-shell/* modules during boot:
    main: null,
    sidebar: null,
    topbar: null,
    helpPopover: null,
    setView: null,
    syncTopbarView: null,
    closeHelpPopover: null,
    toggleSidebar: null,
    openEngineMenu: null,
    closeEngineMenu: null,
    syncEngineBadges: null,
    currentEngineName: null,
    syncMapA11y: null,
    openCmdPalette: null,
    closeCmdPalette: null,
    getCmdIndex: null,
    cancelHomeAsk: null,
    renderProgramDetail: null,
    renderResourceDetail: null,
    renderResourceTestData: null,
    renderScreenDetail: null,
  };

  window.ZL_HAS_CODE_VIEWER = hasCodeViewer;
  window.ZL_HAS_CODE_SEARCH = hasCodeSearch;
  window.ZL_SHELL = shell;
})();
