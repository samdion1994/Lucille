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
    menu: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><line x1="3" y1="6" x2="21" y2="6"/><line x1="3" y1="12" x2="21" y2="12"/><line x1="3" y1="18" x2="21" y2="18"/></svg>',
    close: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>',
    pin: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 17v5"/><path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16h14v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/></svg>',
    link: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>',
    keyboard: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="5" width="20" height="14" rx="2"/><path d="M6 9h.01"/><path d="M10 9h.01"/><path d="M14 9h.01"/><path d="M18 9h.01"/><path d="M8 13h.01"/><path d="M12 13h.01"/><path d="M16 13h.01"/><path d="M7 16h10"/></svg>',
    chevron_down: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m6 9 6 6 6-6"/></svg>',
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

  function prefersReducedMotion() {
    try {
      return Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches);
    } catch {
      return false;
    }
  }

  function renderBreadcrumb(items) {
    const nav = document.createElement('nav');
    nav.className = 'zl-breadcrumb';
    nav.setAttribute('aria-label', 'Breadcrumb');
    const list = Array.isArray(items) ? items.filter((it) => it && it.label != null) : [];
    list.forEach((item, idx) => {
      if (idx > 0) {
        const sep = document.createElement('span');
        sep.className = 'zl-crumb-sep';
        sep.setAttribute('aria-hidden', 'true');
        sep.textContent = '/';
        nav.appendChild(sep);
      }
      const isLast = idx === list.length - 1;
      if (!isLast && typeof item.onClick === 'function') {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'zl-crumb-btn';
        btn.textContent = String(item.label);
        if (item.title) btn.title = String(item.title);
        btn.addEventListener('click', (ev) => item.onClick(ev));
        nav.appendChild(btn);
      } else {
        const span = document.createElement('span');
        span.className = 'zl-crumb-cur';
        span.textContent = String(item.label);
        if (isLast) span.setAttribute('aria-current', 'page');
        if (item.title) span.title = String(item.title);
        nav.appendChild(span);
      }
    });
    return nav;
  }

  const listKeyNavHandlers = new WeakMap();
  function unbindListKeyNav(container) {
    if (!container) return;
    const prev = listKeyNavHandlers.get(container);
    if (prev && typeof container.removeEventListener === 'function') {
      container.removeEventListener('keydown', prev);
    }
    listKeyNavHandlers.delete(container);
  }
  function bindListKeyNav(container, opts = {}) {
    if (!container || typeof container.addEventListener !== 'function') return () => {};
    unbindListKeyNav(container);
    const rowSelector = opts.rowSelector || '.zl-row';
    const isInteractiveTag = (el) => {
      if (!el) return false;
      const tag = String(el.tagName || '').toUpperCase();
      return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || Boolean(el.isContentEditable);
    };
    const visibleRows = () => [...container.querySelectorAll(rowSelector)].filter((el) => (
      !el.hidden
      && el.style?.display !== 'none'
      && el.offsetParent !== null
      && !el.closest?.('[hidden]')
    ));
    const runPageTurn = (ev, fn) => {
      const active = document.activeElement;
      const prevRow = active && typeof active.closest === 'function' ? active.closest(rowSelector) : null;
      const wasInRow = Boolean(prevRow && container.contains(prevRow));
      const firstBefore = visibleRows()[0] || null;
      ev.preventDefault();
      fn(ev);
      const rowsAfter = visibleRows();
      const detached = wasInRow && (prevRow.isConnected === false || !container.contains(prevRow));
      const activeAfter = document.activeElement;
      const droppedFocus = !activeAfter || activeAfter === document.body || activeAfter.isConnected === false;
      if (rowsAfter[0] !== firstBefore || detached || droppedFocus) {
        const target = rowsAfter[0] || container;
        if (target && typeof target.focus === 'function') {
          try { target.focus({ preventScroll: true }); } catch { /* ignore */ }
        }
        if (rowsAfter[0]) rowsAfter[0].scrollIntoView?.({ block: 'nearest' });
      }
    };
    const handler = (ev) => {
      if (!ev || ev.defaultPrevented || ev.isComposing || ev.keyCode === 229) return;
      const active = document.activeElement;
      if (isInteractiveTag(active)) return;
      if (ev.ctrlKey || ev.metaKey || ev.altKey) return;

      if (ev.key === '[' && typeof opts.onPrevPage === 'function') {
        runPageTurn(ev, opts.onPrevPage);
        return;
      }
      if (ev.key === ']' && typeof opts.onNextPage === 'function') {
        runPageTurn(ev, opts.onNextPage);
        return;
      }

      const currentRow = active && typeof active.closest === 'function' ? active.closest(rowSelector) : null;
      const inRow = Boolean(currentRow && container.contains(currentRow));

      if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
        const activeTag = String(active?.tagName || '').toUpperCase();
        if (!inRow && (activeTag === 'BUTTON' || activeTag === 'A')) return;
        const rows = visibleRows();
        if (!rows.length) return;
        const idx = inRow ? rows.indexOf(currentRow) : -1;
        let nextIdx;
        if (ev.key === 'ArrowDown') nextIdx = idx < 0 ? 0 : Math.min(rows.length - 1, idx + 1);
        else nextIdx = idx < 0 ? rows.length - 1 : Math.max(0, idx - 1);
        const target = rows[nextIdx];
        if (!target) return;
        ev.preventDefault();
        if (typeof target.focus === 'function') target.focus();
        target.scrollIntoView?.({ block: 'nearest' });
        return;
      }

      if ((ev.key === 'Home' || ev.key === 'End') && inRow) {
        const rows = visibleRows();
        if (!rows.length) return;
        const target = ev.key === 'Home' ? rows[0] : rows[rows.length - 1];
        if (!target) return;
        ev.preventDefault();
        if (typeof target.focus === 'function') target.focus();
        target.scrollIntoView?.({ block: 'nearest' });
        return;
      }

      if (ev.key === 'Enter' && inRow && typeof opts.onActivate === 'function') {
        const nested = ev.target && typeof ev.target.closest === 'function'
          ? ev.target.closest('button, a, input, select, [data-stop-row]')
          : null;
        if (nested && nested !== currentRow) return;
        ev.preventDefault();
        opts.onActivate(currentRow, ev);
      }
    };
    listKeyNavHandlers.set(container, handler);
    container.addEventListener('keydown', handler);
    return () => {
      if (listKeyNavHandlers.get(container) === handler) {
        listKeyNavHandlers.delete(container);
        container.removeEventListener?.('keydown', handler);
      }
    };
  }

  const MAX_RECENT = 8;
  const recentItems = [];
  function recordRecent(entry) {
    if (!entry || !entry.label) return;
    const key = String(entry.key || `${entry.kind || ''}:${entry.label}:${entry.sub || ''}`);
    const idx = recentItems.findIndex((r) => r.key === key);
    if (idx >= 0) recentItems.splice(idx, 1);
    recentItems.unshift({
      key,
      kind: String(entry.kind || 'Recent'),
      label: String(entry.label),
      sub: String(entry.sub || ''),
      view: String(entry.view || ''),
      detail: entry.detail != null ? String(entry.detail) : '',
      codePath: entry.codePath || '',
      codeLine: entry.codeLine || 1,
      run: typeof entry.run === 'function' ? entry.run : null,
    });
    if (recentItems.length > MAX_RECENT) recentItems.length = MAX_RECENT;
  }
  function getRecentItems() {
    return recentItems.slice();
  }

  // ---------- Transient Shell Toast & Shareable Copy-Link ----------
  let toastHideTimer = null;
  let toastRemoveTimer = null;

  function ensureToastEl() {
    let el = document.getElementById('zl-shell-toast');
    if (el) return el;
    if (!document.body || typeof document.createElement !== 'function') return null;
    el = document.createElement('div');
    el.id = 'zl-shell-toast';
    el.className = 'zl-shell-toast';
    el.classList?.add('zl-shell-toast');
    el.setAttribute('role', 'status');
    el.setAttribute('aria-live', 'polite');
    el.setAttribute('aria-atomic', 'true');
    el.hidden = true;
    document.body.appendChild(el);
    return el;
  }

  function showToast(message, opts = {}) {
    const text = String(message ?? '').trim();
    if (!text) return;
    const el = ensureToastEl();
    if (!el) return;
    clearTimeout(toastHideTimer);
    clearTimeout(toastRemoveTimer);
    el.textContent = text;
    el.hidden = false;
    const reduced = prefersReducedMotion();
    if (reduced || typeof requestAnimationFrame !== 'function') {
      el.classList.add('is-visible');
    } else {
      el.classList.remove('is-visible');
      requestAnimationFrame(() => {
        if (!el.hidden) el.classList.add('is-visible');
      });
    }
    const duration = Math.max(800, Number(opts?.duration) || 2200);
    toastHideTimer = setTimeout(() => {
      el.classList.remove('is-visible');
      if (prefersReducedMotion()) {
        el.hidden = true;
      } else {
        toastRemoveTimer = setTimeout(() => {
          if (!el.classList.contains('is-visible')) el.hidden = true;
        }, 220);
      }
    }, duration);
  }

  function resolveShareUrl(opts = {}) {
    const o = opts && typeof opts === 'object' ? opts : {};
    if (o.url) return String(o.url);
    const view = o.view || shell.getCurrentView?.();
    if (view === 'map' && typeof window.Floorplan?.getShareUrl === 'function') {
      try {
        const mapUrl = window.Floorplan.getShareUrl();
        if (mapUrl) return String(mapUrl);
      } catch { /* fall back to window.location.href */ }
    }
    const href = String(window.location?.href || '');
    if (o.hash) {
      const base = href.split('#')[0];
      const hStr = String(o.hash);
      return base + (hStr.startsWith('#') ? hStr : '#' + hStr);
    }
    if (href) return href;
    return String(window.location?.hash || '');
  }

  async function copyShareLink(opts = {}) {
    const url = resolveShareUrl(opts);
    if (!url) return false;
    let ok = false;
    try {
      if (typeof navigator !== 'undefined' && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(url);
        ok = true;
      }
    } catch { /* fall back to execCommand */ }
    if (!ok && typeof document !== 'undefined' && document.body && typeof document.createElement === 'function') {
      const prevFocus = document.activeElement;
      let ta = null;
      try {
        ta = document.createElement('textarea');
        ta.value = url;
        ta.setAttribute('readonly', '');
        ta.setAttribute('aria-hidden', 'true');
        ta.style.position = 'fixed';
        ta.style.top = '-9999px';
        ta.style.left = '-9999px';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        if (typeof ta.select === 'function') ta.select();
        if (typeof ta.setSelectionRange === 'function') ta.setSelectionRange(0, url.length);
        if (typeof document.execCommand === 'function') {
          ok = Boolean(document.execCommand('copy'));
        }
      } catch {
        ok = false;
      } finally {
        if (ta && ta.parentNode && typeof ta.parentNode.removeChild === 'function') {
          try { ta.parentNode.removeChild(ta); } catch { /* ignore */ }
        } else if (ta && typeof ta.remove === 'function') {
          try { ta.remove(); } catch { /* ignore */ }
        }
        if (prevFocus && prevFocus !== ta && prevFocus.isConnected !== false && typeof prevFocus.focus === 'function') {
          try { prevFocus.focus({ preventScroll: true }); } catch { /* ignore */ }
        }
      }
    }
    if (!ok && typeof SC.copy === 'function') {
      try { ok = Boolean(await SC.copy(url)); } catch { ok = false; }
    }
    if (ok) {
      showToast(opts?.toastMessage || 'Link copied to clipboard');
    } else {
      showToast('Unable to copy link');
    }
    return ok;
  }

  function renderCopyLinkButton(opts = {}) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'zl-btn zl-copy-link-btn';
    btn.classList?.add('zl-btn', 'zl-copy-link-btn');
    const labelText = String(opts?.label || 'Copy link');
    btn.title = String(opts?.title || 'Copy shareable link');
    btn.setAttribute('aria-label', btn.title);
    btn.innerHTML = `${ICONS.link}<span class="zl-btn-label">${h(labelText)}</span>`;
    let resetTimer = null;
    btn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      const span = btn.querySelector('.zl-btn-label');
      copyShareLink(opts).then((ok) => {
        if (!ok || !span) return;
        clearTimeout(resetTimer);
        span.textContent = 'Copied';
        btn.classList.add('is-copied');
        resetTimer = setTimeout(() => {
          span.textContent = labelText;
          btn.classList.remove('is-copied');
        }, 1400);
      });
    });
    return btn;
  }

  // ---------- Pinned Watchlist (persisted per repo in localStorage) ----------
  const MAX_PINNED = 40;
  const pinRepoScope = String(projectName || '')
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 48);
  const pinRootRaw = String(G.meta?.root || G.meta?.repo || '').trim();
  let pinRootHash = '';
  if (pinRootRaw) {
    let hash = 2166136261;
    for (let i = 0; i < pinRootRaw.length; i += 1) {
      hash ^= pinRootRaw.charCodeAt(i);
      hash = Math.imul(hash, 16777619);
    }
    pinRootHash = (hash >>> 0).toString(36).slice(0, 7);
  }
  const pinScopeParts = [pinRepoScope, pinRootHash].filter(Boolean);
  const PINNED_KEY = pinScopeParts.length
    ? `zl-pinned-items:v1:${pinScopeParts.join(':')}`
    : 'zl-pinned-items:v1';

  function normalizePinnedItem(raw) {
    if (!raw || typeof raw !== 'object') return null;
    const key = String(raw.key || '').trim();
    const label = String(raw.label || '').trim();
    if (!key || !label) return null;
    return {
      key,
      label,
      sub: String(raw.sub || ''),
      kind: String(raw.kind || 'Item'),
      view: String(raw.view || ''),
      detail: raw.detail != null ? String(raw.detail) : '',
      codePath: String(raw.codePath || ''),
    };
  }

  function loadPinnedItems() {
    try {
      if (typeof localStorage === 'undefined' || !localStorage?.getItem) return [];
      const raw = localStorage.getItem(PINNED_KEY);
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) return [];
      const out = [];
      const seen = new Set();
      for (const entry of parsed) {
        const norm = normalizePinnedItem(entry);
        if (!norm || seen.has(norm.key)) continue;
        seen.add(norm.key);
        out.push(norm);
        if (out.length >= MAX_PINNED) break;
      }
      return out;
    } catch {
      return [];
    }
  }

  let pinnedItems = loadPinnedItems();
  const pinSubscribers = new Set();

  function savePinnedItems() {
    try {
      if (typeof localStorage === 'undefined' || !localStorage?.setItem) return;
      localStorage.setItem(PINNED_KEY, JSON.stringify(pinnedItems));
    } catch { /* ignore storage quota or privacy-mode errors */ }
  }

  function syncPinButtonState(btn, pinned, label) {
    if (!btn) return;
    btn.setAttribute('aria-pressed', pinned ? 'true' : 'false');
    btn.classList.toggle('is-pinned', pinned);
    const lbl = label || btn.dataset.pinLabel || 'item';
    btn.title = pinned ? `Unpin ${lbl}` : `Pin ${lbl} to sidebar`;
    btn.setAttribute('aria-label', pinned ? `Unpin ${lbl}` : `Pin ${lbl}`);
    const span = btn.querySelector('.zl-pin-label');
    if (span) span.textContent = pinned ? 'Pinned' : 'Pin';
  }

  function notifyPinnedChange() {
    try {
      document.querySelectorAll?.('.zl-pin-btn[data-pin-key]').forEach((btn) => {
        const k = btn.dataset.pinKey || btn.getAttribute('data-pin-key') || '';
        if (k) syncPinButtonState(btn, isPinned(k), btn.dataset.pinLabel || '');
      });
    } catch { /* ignore */ }
    for (const fn of [...pinSubscribers]) {
      try { fn(getPinnedItems()); } catch { /* ignore */ }
    }
  }

  function onPinnedChange(fn) {
    if (typeof fn !== 'function') return () => {};
    pinSubscribers.add(fn);
    return () => { pinSubscribers.delete(fn); };
  }

  function getPinnedItems() {
    return pinnedItems.map((it) => ({ ...it }));
  }

  function isPinned(key) {
    const k = String(key || '').trim();
    return Boolean(k && pinnedItems.some((it) => it.key === k));
  }

  function togglePin(item) {
    const rawKey = typeof item === 'string' ? item : item?.key;
    const key = String(rawKey || '').trim();
    if (!key) return false;
    const idx = pinnedItems.findIndex((it) => it.key === key);
    if (idx >= 0) {
      const removed = pinnedItems[idx];
      pinnedItems.splice(idx, 1);
      savePinnedItems();
      notifyPinnedChange();
      showToast(`Unpinned ${removed.label || item?.label || key}`);
      return false;
    }
    const norm = normalizePinnedItem(item);
    if (!norm) return false;
    pinnedItems.unshift(norm);
    if (pinnedItems.length > MAX_PINNED) pinnedItems.length = MAX_PINNED;
    savePinnedItems();
    notifyPinnedChange();
    showToast(`Pinned ${norm.label}`);
    return true;
  }

  function openPinnedItem(item) {
    if (!item || typeof item !== 'object') return false;
    const view = String(item.view || '').trim();
    const detail = String(item.detail || '').trim();
    let detailMissing = false;
    if (view && detail) {
      if (typeof detailHandlers[view] === 'function') {
        shell.setView?.(view, { skipRender: true, skipPush: true });
        const handled = Boolean(detailHandlers[view](detail, { fromHash: false, skipPush: false }));
        if (handled) return true;
        detailMissing = true;
      } else if (view === 'programs' && typeof shell.renderProgramDetail === 'function') {
        const f = files.find((x) => x.p === detail || x.name === detail);
        if (f) {
          shell.setView?.('programs', { skipRender: true, skipPush: true });
          shell.renderProgramDetail({
            path: f.p,
            name: f.name || f.p.split('/').pop(),
            lang: (f.l || f.kind || '').toUpperCase(),
            desc: f.d || '',
            loc: f.loc || 0,
          }, shell.views.programs);
          return true;
        }
        detailMissing = true;
      }
    }
    const cmdList = shell.getCmdIndex?.() || [];
    const cmdHit = cmdList.find((x) => x.key === item.key && typeof x.run === 'function');
    if (cmdHit) {
      cmdHit.run();
      return true;
    }
    if (detailMissing) {
      showToast(`${item.label || detail} is no longer in this scan`);
    }
    if (view) {
      shell.setView?.(view);
      return !detailMissing;
    }
    if (item.codePath && !detailMissing) {
      openCode(item.codePath, { label: item.label });
      return true;
    }
    return false;
  }

  function renderPinButton(item) {
    const norm = normalizePinnedItem(item) || {
      key: String(item?.key || ''),
      label: String(item?.label || 'Item'),
      sub: String(item?.sub || ''),
      kind: String(item?.kind || 'Item'),
      view: String(item?.view || ''),
      detail: item?.detail != null ? String(item.detail) : '',
      codePath: String(item?.codePath || ''),
    };
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'zl-btn zl-pin-btn';
    btn.classList?.add('zl-btn', 'zl-pin-btn');
    btn.dataset.pinKey = norm.key;
    btn.dataset.pinLabel = norm.label;
    btn.setAttribute('data-pin-key', norm.key);
    btn.innerHTML = `${ICONS.pin}<span class="zl-pin-label">Pin</span>`;
    syncPinButtonState(btn, isPinned(norm.key), norm.label);
    btn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      const nextPinned = togglePin(norm);
      syncPinButtonState(btn, nextPinned, norm.label);
    });
    return btn;
  }

  // ---------- Skeleton Shimmer & Progressive Chunked Rendering ----------
  const SKELETON_WIDTHS = ['92%', '78%', '86%', '68%', '84%', '60%'];
  function renderSkeletonLines(count = 6) {
    const n = Math.max(1, Math.min(40, Math.floor(Number(count) || 6)));
    const wrap = document.createElement('div');
    wrap.className = 'zl-skeleton';
    wrap.classList?.add('zl-skeleton');
    wrap.setAttribute('role', 'status');
    wrap.setAttribute('aria-label', 'Loading');
    wrap.setAttribute('aria-busy', 'true');
    for (let i = 0; i < n; i++) {
      const line = document.createElement('div');
      line.className = 'zl-skeleton-line';
      line.classList?.add('zl-skeleton-line');
      line.style.width = SKELETON_WIDTHS[i % SKELETON_WIDTHS.length];
      wrap.appendChild(line);
    }
    return wrap;
  }

  function appendRenderedChunk(container, items, start, end, renderItem, isFirstAndCleared) {
    const useFrag = typeof document.createDocumentFragment === 'function';
    const frag = useFrag ? document.createDocumentFragment() : null;
    let htmlBuf = '';
    const flushHtml = () => {
      if (!htmlBuf) return;
      if (isFirstAndCleared && !container.children?.length && typeof container.insertAdjacentHTML !== 'function') {
        container.innerHTML = htmlBuf;
      } else if (typeof container.insertAdjacentHTML === 'function') {
        container.insertAdjacentHTML('beforeend', htmlBuf);
      } else {
        const tmp = document.createElement('div');
        tmp.innerHTML = htmlBuf;
        for (const ch of [...(tmp.children || [])]) container.appendChild(ch);
      }
      htmlBuf = '';
    };
    const appendNode = (node) => {
      if (!node) return;
      if (htmlBuf) flushHtml();
      if (frag) frag.appendChild(node);
      else container.appendChild(node);
    };
    for (let i = start; i < end; i++) {
      const out = renderItem(items[i], i);
      if (out == null) continue;
      if (typeof out === 'string') {
        if (frag && frag.childNodes?.length) {
          container.appendChild(frag);
        }
        htmlBuf += out;
      } else if (Array.isArray(out)) {
        for (const child of out) appendNode(child);
      } else {
        appendNode(out);
      }
    }
    if (frag && frag.childNodes?.length) container.appendChild(frag);
    if (htmlBuf) flushHtml();
  }

  function renderChunkedRows(container, items, renderItem, opts = {}) {
    if (!container || !Array.isArray(items) || typeof renderItem !== 'function') {
      return { cancel() {} };
    }
    const chunkSize = Math.max(1, Math.floor(Number(opts?.chunkSize) || 80));
    const shouldClear = opts?.clear !== false;
    if (shouldClear) {
      container.innerHTML = '';
    }
    const total = items.length;
    if (total === 0) {
      opts?.onChunk?.(0, 0);
      opts?.onDone?.();
      return { cancel() {} };
    }

    let cancelled = false;
    let rafId = null;
    let timerId = null;
    let cursor = Math.min(chunkSize, total);

    appendRenderedChunk(container, items, 0, cursor, renderItem, shouldClear);
    opts?.onChunk?.(cursor, total);

    if (cursor >= total) {
      opts?.onDone?.();
      return { cancel() {} };
    }

    const scheduleNext = () => {
      if (cancelled) return;
      const step = () => {
        rafId = null;
        timerId = null;
        if (cancelled || container.isConnected === false) return;
        const nextEnd = Math.min(cursor + chunkSize, total);
        appendRenderedChunk(container, items, cursor, nextEnd, renderItem, false);
        cursor = nextEnd;
        opts?.onChunk?.(cursor, total);
        if (cursor < total) scheduleNext();
        else opts?.onDone?.();
      };
      if (typeof requestAnimationFrame === 'function') {
        rafId = requestAnimationFrame(step);
      } else {
        timerId = setTimeout(step, 0);
      }
    };

    scheduleNext();

    return {
      cancel() {
        cancelled = true;
        if (rafId !== null && typeof cancelAnimationFrame === 'function') {
          cancelAnimationFrame(rafId);
          rafId = null;
        }
        if (timerId !== null) {
          clearTimeout(timerId);
          timerId = null;
        }
      },
    };
  }

  const views = {};
  function registerView(name, fn) {
    views[name] = fn;
  }

  const detailHandlers = {};
  function registerDetailHandler(view, fn) {
    if (!view || typeof fn !== 'function') return;
    detailHandlers[view] = fn;
    shell._onDetailHandlerRegistered?.(view, fn);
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
    highlightInlineCode,
    resourceSourceInfo,
    ensureCodeViewerDocked,
    openMockOnMap,
    shellArg,
    openInMap,
    playInMap,
    showScreenBehind,
    prefersReducedMotion,
    renderBreadcrumb,
    bindListKeyNav,
    unbindListKeyNav,
    recordRecent,
    getRecentItems,
    showToast,
    copyShareLink,
    renderCopyLinkButton,
    getPinnedItems,
    isPinned,
    togglePin,
    openPinnedItem,
    onPinnedChange,
    renderPinButton,
    renderSkeletonLines,
    renderChunkedRows,
    views,
    registerView,
    detailHandlers,
    registerDetailHandler,
    // Populated by sibling 95-shell/* modules during boot:
    main: null,
    sidebar: null,
    setView: null,
    setDetailRoute: null,
    clearDetailRoute: null,
    getActiveDetail: null,
    announceRoute: null,
    triggerViewEnter: null,
    syncSidebarActive: null,
    updateNavIndicator: null,
    closeMobileDrawer: null,
    openEngineMenu: null,
    closeEngineMenu: null,
    syncEngineBadges: null,
    currentEngineName: null,
    syncMapA11y: null,
    openCmdPalette: null,
    closeCmdPalette: null,
    getCmdIndex: null,
    shortcutsModal: null,
    openShortcutsModal: null,
    closeShortcutsModal: null,
    isShortcutsModalOpen: null,
    cancelHomeAsk: null,
    stopBmsRo: null,
    renderProgramDetail: null,
    renderResourceDetail: null,
    renderResourceTestData: null,
    renderScreenDetail: null,
  };

  window.ZL_HAS_CODE_VIEWER = hasCodeViewer;
  window.ZL_SHELL = shell;
})();
