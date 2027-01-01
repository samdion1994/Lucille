// lucille: Domains grid view.
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;
  const {
    SC,
    h,
    hk,
    projectName,
    ICONS,
    files,
    nodes,
    uniqueFlows,
    searchBoxHtml,
    bindSearchBox,
    openInMap,
    hasCodeViewer,
    shellArg,
    copyText,
  } = S;

  // ---------- Extraction Planner Helpers & State ----------
  const sliceState = {
    open: false,
    groupBy: 'domain',
    loading: false,
    error: '',
    report: null,
    fetchSeq: 0,
    openapiTarget: '',
    openapiLoading: false,
    openapiError: '',
    openapiDoc: null,
    openapiSeq: 0,
    showRawOpenApi: false,
  };

  function getLiveServer() {
    if (SC?.exported) return null;
    const srv = (typeof window !== 'undefined' && window.FLOORPLAN_SERVER) || S.SERVER || null;
    return srv && typeof srv === 'object' ? srv : null;
  }

  function getAuthToken(srv) {
    if (srv && srv.token !== undefined && srv.token !== null && String(srv.token) !== '') {
      return String(srv.token);
    }
    if (typeof window !== 'undefined' && window.FLOORPLAN_TOKEN) {
      return String(window.FLOORPLAN_TOKEN);
    }
    const meta = typeof document !== 'undefined'
      ? document.querySelector?.('meta[name="floorplan-token"]')
      : null;
    return String(meta?.getAttribute?.('content') || '');
  }

  async function sliceApiGet(url) {
    const srv = getLiveServer();
    if (!srv) throw new Error('Live Floorplan server is not available.');
    const headers = {};
    const token = getAuthToken(srv);
    if (token) headers['X-Floorplan-Token'] = token;
    const res = await fetch(url, { method: 'GET', headers, cache: 'no-store' });
    let data = {};
    if (typeof res.text === 'function') {
      const txt = await res.text();
      if (txt) {
        try { data = JSON.parse(txt); } catch { data = { error: txt }; }
      }
    } else if (typeof res.json === 'function') {
      data = await res.json();
    }
    if (!res.ok) throw new Error(data?.error || `Request failed (${res.status})`);
    return data;
  }

  function formatStoreLabel(st) {
    if (typeof st === 'string') return st;
    if (!st || typeof st !== 'object') return '';
    const nm = st.name || st.store || st.label || '';
    const kind = st.kind ? ` (${st.kind})` : '';
    return nm ? `${nm}${kind}` : '';
  }

  function countSchemaFields(schema, schemas) {
    if (!schema || typeof schema !== 'object') return 0;
    if (typeof schema.$ref === 'string') {
      const refName = schema.$ref.replace(/^#\/components\/schemas\//, '');
      const resolved = schemas && schemas[refName];
      return resolved && resolved.properties ? Object.keys(resolved.properties).length : 0;
    }
    if (schema.properties && typeof schema.properties === 'object') {
      const entries = Object.values(schema.properties);
      let nestedTotal = 0;
      let hasRefProp = false;
      for (const prop of entries) {
        if (prop && typeof prop === 'object' && typeof prop.$ref === 'string') {
          hasRefProp = true;
          nestedTotal += countSchemaFields(prop, schemas);
        }
      }
      if (hasRefProp && nestedTotal > 0) return nestedTotal;
      return entries.length;
    }
    return 0;
  }

  function extractOpenApiEndpoints(doc) {
    const paths = doc && typeof doc.paths === 'object' && doc.paths ? doc.paths : {};
    const schemas = doc?.components?.schemas || {};
    const httpMethods = new Set(['get', 'post', 'put', 'patch', 'delete', 'head', 'options']);
    const list = [];
    for (const [pathStr, pathItem] of Object.entries(paths)) {
      if (!pathItem || typeof pathItem !== 'object') continue;
      let foundMethod = false;
      for (const [key, op] of Object.entries(pathItem)) {
        const low = key.toLowerCase();
        if (!httpMethods.has(low) || !op || typeof op !== 'object') continue;
        foundMethod = true;
        const reqSchema = op.requestBody?.content?.['application/json']?.schema;
        const fieldCount = countSchemaFields(reqSchema, schemas);
        list.push({
          method: low.toUpperCase(),
          path: pathStr,
          summary: String(op.summary || op.description || op.operationId || ''),
          fieldCount,
        });
      }
      if (!foundMethod) {
        list.push({ method: 'POST', path: pathStr, summary: '', fieldCount: 0 });
      }
    }
    return list;
  }

  function renderOpenApiPreviewHtml(doc) {
    const endpoints = extractOpenApiEndpoints(doc);
    const apiVer = String(doc.openapi || '3.1.0');
    const apiTitle = String(doc.info?.title || '').trim();
    const rawShown = Boolean(sliceState.showRawOpenApi);
    const listHtml = endpoints.length
      ? `<div class="zl-slice-api-list">
          ${endpoints.map((ep) => `
            <div class="zl-slice-api-row">
              <span class="zl-slice-method is-${hk(ep.method.toLowerCase())}">${h(ep.method)}</span>
              <code class="zl-slice-api-path">${h(ep.path)}</code>
              ${ep.summary ? `<span class="zl-slice-api-summary zl-trunc" title="${hk(ep.summary)}">${h(ep.summary)}</span>` : ''}
              ${ep.fieldCount > 0 ? `<span class="zl-badge muted zl-slice-api-fields">${ep.fieldCount} ${ep.fieldCount === 1 ? 'field' : 'fields'}</span>` : ''}
            </div>
          `).join('')}
        </div>`
      : '<div class="zl-slice-state">No endpoints defined in this OpenAPI preview.</div>';

    return `
      <div class="zl-slice-openapi-hdr">
        <div class="zl-slice-openapi-title">
          <strong>API Endpoints</strong>
          ${apiTitle ? `<span class="zl-slice-api-name">${h(apiTitle)}</span>` : ''}
          <span class="zl-mono zl-slice-api-ver">OpenAPI ${h(apiVer)}</span>
        </div>
        <div class="zl-slice-openapi-controls">
          <button type="button" class="zl-back-btn zl-slice-raw-btn" data-slice-toggle-raw="1" aria-expanded="${rawShown ? 'true' : 'false'}">${rawShown ? 'Hide raw OpenAPI JSON' : 'Show raw OpenAPI JSON'}</button>
          <button type="button" class="zl-copy-btn" data-slice-copy-openapi="1">Copy OpenAPI JSON</button>
        </div>
      </div>
      ${listHtml}
      <pre class="zl-slice-openapi-pre" ${rawShown ? '' : 'hidden'}>${h(JSON.stringify(doc, null, 2))}</pre>
    `;
  }

  function renderSlicePanelInner() {
    const modes = [
      { key: 'domain', label: 'Domain' },
      { key: 'transaction', label: 'Transaction' },
      { key: 'batch', label: 'Batch' },
    ];
    const tierLabels = {
      ready: 'Easy',
      moderate: 'Moderate',
      coupled: 'Tightly coupled',
    };
    const report = sliceState.report;
    const slices = Array.isArray(report?.slices) ? report.slices : [];
    const readyCount = Number.isFinite(Number(report?.summary?.ready))
      ? Number(report.summary.ready)
      : slices.filter((s) => s.tier === 'ready').length;
    const modCount = Number.isFinite(Number(report?.summary?.moderate))
      ? Number(report.summary.moderate)
      : slices.filter((s) => s.tier === 'moderate').length;
    const coupledCount = Number.isFinite(Number(report?.summary?.coupled))
      ? Number(report.summary.coupled)
      : slices.filter((s) => s.tier === 'coupled').length;

    let bodyHtml = '';
    if (sliceState.loading) {
      bodyHtml = '<div class="zl-slice-state">Analyzing extraction readiness…</div>';
    } else if (sliceState.error) {
      bodyHtml = `<div class="zl-mock-error-box" role="alert"><strong>Extraction planner error:</strong> ${h(sliceState.error)}</div>`;
    } else if (!slices.length) {
      bodyHtml = '<div class="zl-slice-state">No extraction candidates found for this grouping.</div>';
    } else {
      bodyHtml = `
        <div class="zl-slice-summary">
          <span class="zl-badge green">${readyCount} easy</span>
          <span class="zl-badge peach">${modCount} moderate</span>
          <span class="zl-badge red">${coupledCount} tightly coupled</span>
        </div>
        <div class="zl-slice-list">
          ${slices.map((s) => {
            const score = Math.max(0, Math.min(100, Math.round(Number(s.readinessScore ?? s.score) || 0)));
            const tier = String(s.tier || (score >= 75 ? 'ready' : score >= 45 ? 'moderate' : 'coupled')).toLowerCase();
            const tierBadgeCls = tier === 'ready' ? 'green' : (tier === 'moderate' ? 'peach' : 'red');
            const tierLabel = tierLabels[tier] || tier;
            const title = s.label || s.name || s.id || 'Area';
            const targetKey = s.id || s.name || title;
            const progs = Array.isArray(s.programs) ? s.programs : [];
            const copybooks = Array.isArray(s.copybooks)
              ? s.copybooks
              : [...(Array.isArray(s.exclusiveCopybooks) ? s.exclusiveCopybooks : []), ...(Array.isArray(s.sharedCopybooks) ? s.sharedCopybooks : [])];
            const stores = Array.isArray(s.sharedMutableStores) ? s.sharedMutableStores : [];
            const deductions = Array.isArray(s.deductions) ? s.deductions : [];
            const extCallers = Array.isArray(s.externalCallers) ? s.externalCallers.length : (Number(s.metrics?.externalCallersCount) || 0);
            const extCallees = Array.isArray(s.externalCallees) ? s.externalCallees.length : (Number(s.metrics?.externalCalleesCount) || 0);
            const mockPct = s.metrics?.mockCoveragePct ?? s.mockCoveragePct;
            const rawSummary = String(s.summary || '').trim();
            const cleanSummary = rawSummary && !/^domain slice from node\s+/i.test(rawSummary) ? rawSummary : '';
            const metricParts = [
              `${progs.length} ${progs.length === 1 ? 'program' : 'programs'}`,
              `${copybooks.length} ${copybooks.length === 1 ? 'copybook' : 'copybooks'}`,
            ];
            if (typeof mockPct === 'number') {
              metricParts.push(`${Math.round(mockPct)}% tested`);
            }
            if (extCallers + extCallees > 0) {
              const extTotal = extCallers + extCallees;
              metricParts.push(`${extTotal} external ${extTotal === 1 ? 'link' : 'links'}`);
            }
            const cliCmd = `lu slice --by ${sliceState.groupBy} --target ${shellArg(targetKey)}`;
            const isOpenApiShown = sliceState.openapiTarget === targetKey;

            return `
              <article class="zl-slice-card is-${hk(tier)}">
                <div class="zl-slice-card-top">
                  <div class="zl-slice-card-head">
                    <div class="zl-slice-title-row">
                      <h3 class="zl-mono">${h(title)}</h3>
                      <span class="zl-badge ${tierBadgeCls}" data-tier="${hk(tier)}">${h(tierLabel)}</span>
                    </div>
                    ${cleanSummary ? `<p class="zl-slice-desc">${h(cleanSummary)}</p>` : ''}
                    <div class="zl-slice-metrics">${metricParts.map((pt, idx) => `<span>${idx ? '· ' : ''}${h(pt)}</span>`).join('')}</div>
                  </div>
                  <div class="zl-slice-score-box">
                    <span class="zl-mono zl-slice-score-num is-${hk(tier)}">${score}<small>/100</small></span>
                  </div>
                </div>
                <div class="zl-bar-track zl-slice-bar">
                  <div class="zl-bar-fill zl-slice-bar-fill is-${hk(tier)}" style="width:${score}%"></div>
                </div>
                ${stores.length ? `
                  <div class="zl-slice-subsec">
                    <span class="zl-slice-subsec-lbl">Shared data (${stores.length}):</span>
                    <div class="zl-slice-chips">
                      ${stores.slice(0, 8).map((st) => `<span class="zl-badge peach">${h(formatStoreLabel(st))}</span>`).join('')}
                    </div>
                  </div>
                ` : ''}
                ${deductions.length ? `
                  <ul class="zl-slice-deductions">
                    ${deductions.slice(0, 5).map((d) => `
                      <li>
                        <span class="zl-mono zl-slice-pts">-${Number(d.points) || 0} pts</span>
                        <span>${h(d.reason || d.factor || 'Coupling penalty')}</span>
                      </li>
                    `).join('')}
                  </ul>
                ` : ''}
                <div class="zl-slice-card-actions">
                  <button type="button" class="zl-back-btn" data-slice-openapi="${hk(targetKey)}" aria-expanded="${isOpenApiShown ? 'true' : 'false'}">
                    ${ICONS.code}
                    <span>${isOpenApiShown ? 'Hide API Preview' : 'API Preview'}</span>
                  </button>
                  <button type="button" class="zl-copy-btn" data-cmd="${hk(cliCmd)}" title="Copy lu slice CLI command">Copy CLI</button>
                </div>
                ${isOpenApiShown ? `
                  <div class="zl-slice-openapi-box">
                    ${sliceState.openapiLoading
                      ? '<div class="zl-slice-state">Generating API preview…</div>'
                      : (sliceState.openapiError
                        ? `<div class="zl-mock-error-box" role="alert">${h(sliceState.openapiError)}</div>`
                        : (sliceState.openapiDoc
                          ? renderOpenApiPreviewHtml(sliceState.openapiDoc)
                          : '<div class="zl-slice-state">No API preview returned for this area.</div>'))}
                  </div>
                ` : ''}
              </article>
            `;
          }).join('')}
        </div>
      `;
    }

    return `
      <div class="zl-slice-hdr">
        <div>
          <h2>Extraction Planner</h2>
          <p>How easy is each area to extract? Score 0–100, blockers, and API preview</p>
        </div>
        <div class="zl-slice-controls">
          <div class="zl-slice-mode-pills" role="group" aria-label="Grouping strategy">
            ${modes.map((m) => `<button type="button" class="zl-filter-pill ${sliceState.groupBy === m.key ? 'active' : ''}" aria-pressed="${sliceState.groupBy === m.key ? 'true' : 'false'}" data-slice-by="${hk(m.key)}">${h(m.label)}</button>`).join('')}
          </div>
          <button type="button" class="zl-back-btn" id="zl-slice-refresh-btn" ${sliceState.loading ? 'disabled' : ''}>${ICONS.refresh}<span>Refresh</span></button>
          <button type="button" class="zl-back-btn" id="zl-slice-close-btn" aria-label="Close extraction planner">×</button>
        </div>
      </div>
      ${bodyHtml}
    `;
  }

  // ---------- View: Domains ----------
  const domainState = { query: '' };

  function renderDomains() {
    const main = S.main;
    if (!main) return;
    const cvEnabled = hasCodeViewer();
    const isLiveServer = Boolean(getLiveServer());
    const sliceEnabled = cvEnabled && isLiveServer;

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

    if (!sliceEnabled) sliceState.open = false;

    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Domains</h1>
            <p id="zl-domain-sub">Business areas across ${h(projectName)} · Showing ${items.length} of ${items.length} domains</p>
          </div>
          <div class="zl-domain-hdr-right zl-domains-controls">
            ${sliceEnabled ? `<button type="button" class="zl-back-btn zl-slice-toggle-btn${sliceState.open ? ' active' : ''}" id="zl-slice-toggle-btn" aria-expanded="${sliceState.open ? 'true' : 'false'}" aria-controls="zl-slice-panel">${ICONS.layers}<span>Extraction Planner</span></button>` : ''}
            ${searchBoxHtml('zl-domain-filter', 'Search domains or summaries...', domainState.query)}
          </div>
        </header>
        ${sliceEnabled ? `<section class="zl-slice-panel" id="zl-slice-panel" aria-label="Extraction Planner" ${sliceState.open ? '' : 'hidden'}></section>` : ''}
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
    const grid = document.getElementById('zl-domain-grid');
    const cards = Array.from(main.querySelectorAll('.zl-domain-card'));
    const empty = document.getElementById('zl-domain-empty');
    const sub = document.getElementById('zl-domain-sub');
    const apply = (q) => {
      domainState.query = String(q ?? '');
      const needle = domainState.query.trim().toLowerCase();
      let shown = 0;
      for (const c of cards) {
        const hit = !needle || (c.dataset.search || '').includes(needle);
        c.hidden = !hit;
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
    if (grid) {
      S.bindListKeyNav?.(grid, {
        rowSelector: '.zl-domain-card:not([hidden])',
        onActivate: (el) => openInMap('n:' + el.dataset.id),
      });
    }
    if (domainState.query) apply(domainState.query);

    if (sliceEnabled) {
      const panelEl = document.getElementById('zl-slice-panel');
      const toggleBtn = document.getElementById('zl-slice-toggle-btn');

      const paintSlicePanel = () => {
        if (!panelEl) return;
        panelEl.hidden = !sliceState.open;
        if (toggleBtn) {
          toggleBtn.setAttribute('aria-expanded', String(sliceState.open));
          toggleBtn.classList.toggle('active', sliceState.open);
        }
        if (!sliceState.open) return;
        panelEl.innerHTML = renderSlicePanelInner();
        bindSlicePanelHandlers();
      };

      const loadSlices = async (groupBy) => {
        sliceState.groupBy = groupBy || sliceState.groupBy || 'domain';
        sliceState.loading = true;
        sliceState.error = '';
        sliceState.openapiTarget = '';
        sliceState.openapiDoc = null;
        sliceState.openapiError = '';
        sliceState.showRawOpenApi = false;
        const seq = ++sliceState.fetchSeq;
        paintSlicePanel();
        try {
          const data = await sliceApiGet(`/api/slice?by=${encodeURIComponent(sliceState.groupBy)}&openapi=0`);
          if (seq !== sliceState.fetchSeq) return;
          sliceState.report = data;
        } catch (err) {
          if (seq !== sliceState.fetchSeq) return;
          sliceState.report = null;
          sliceState.error = err?.message || 'Failed to analyze extraction readiness.';
        } finally {
          if (seq === sliceState.fetchSeq) {
            sliceState.loading = false;
            paintSlicePanel();
          }
        }
      };

      const loadOpenApiPreview = async (targetKey) => {
        if (sliceState.openapiTarget === targetKey) {
          sliceState.openapiTarget = '';
          sliceState.openapiDoc = null;
          sliceState.openapiError = '';
          sliceState.showRawOpenApi = false;
          paintSlicePanel();
          return;
        }
        sliceState.openapiTarget = targetKey;
        sliceState.showRawOpenApi = false;
        const existingSlice = (sliceState.report?.slices || []).find((s) => (s.id || s.name || s.label) === targetKey);
        if (existingSlice?.openapi) {
          sliceState.openapiDoc = existingSlice.openapi;
          sliceState.openapiLoading = false;
          sliceState.openapiError = '';
          paintSlicePanel();
          return;
        }
        sliceState.openapiLoading = true;
        sliceState.openapiError = '';
        sliceState.openapiDoc = null;
        const seq = ++sliceState.openapiSeq;
        paintSlicePanel();
        try {
          const url = `/api/slice?by=${encodeURIComponent(sliceState.groupBy)}&target=${encodeURIComponent(targetKey)}&openapi=1`;
          const data = await sliceApiGet(url);
          if (seq !== sliceState.openapiSeq) return;
          const matched = (data?.slices || []).find((s) => (s.id || s.name || s.label) === targetKey);
          sliceState.openapiDoc = data?.openapi || matched?.openapi || null;
        } catch (err) {
          if (seq !== sliceState.openapiSeq) return;
          sliceState.openapiError = err?.message || 'Failed to load OpenAPI preview.';
        } finally {
          if (seq === sliceState.openapiSeq) {
            sliceState.openapiLoading = false;
            paintSlicePanel();
          }
        }
      };

      const bindSlicePanelHandlers = () => {
        if (!panelEl) return;
        panelEl.querySelectorAll('[data-slice-by]').forEach((btn) => {
          btn.addEventListener('click', () => {
            const nextBy = btn.dataset.sliceBy || 'domain';
            if (nextBy !== sliceState.groupBy || !sliceState.report) {
              loadSlices(nextBy);
            }
          });
        });
        panelEl.querySelector('#zl-slice-refresh-btn')?.addEventListener('click', () => {
          loadSlices(sliceState.groupBy);
        });
        panelEl.querySelector('#zl-slice-close-btn')?.addEventListener('click', () => {
          sliceState.open = false;
          paintSlicePanel();
        });
        panelEl.querySelectorAll('[data-slice-openapi]').forEach((btn) => {
          btn.addEventListener('click', () => {
            loadOpenApiPreview(btn.dataset.sliceOpenapi || '');
          });
        });
        panelEl.querySelectorAll('[data-cmd]').forEach((btn) => {
          btn.addEventListener('click', () => {
            copyText(btn.dataset.cmd, btn);
          });
        });
        panelEl.querySelectorAll('[data-slice-toggle-raw]').forEach((btn) => {
          btn.addEventListener('click', () => {
            sliceState.showRawOpenApi = !sliceState.showRawOpenApi;
            paintSlicePanel();
          });
        });
        panelEl.querySelectorAll('[data-slice-copy-openapi]').forEach((btn) => {
          btn.addEventListener('click', () => {
            if (sliceState.openapiDoc) {
              copyText(JSON.stringify(sliceState.openapiDoc, null, 2), btn);
            }
          });
        });
      };

      toggleBtn?.addEventListener('click', () => {
        sliceState.open = !sliceState.open;
        if (sliceState.open && !sliceState.report) {
          loadSlices(sliceState.groupBy);
        } else {
          paintSlicePanel();
        }
      });

      if (sliceState.open) {
        paintSlicePanel();
      }
    }
  }

  S.registerView('domains', renderDomains);
})();
