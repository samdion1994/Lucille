// lucille: Domains grid view and Domain Dossier detail view.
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
    links,
    routes,
    screens,
    datasets,
    codeMap,
    uniqueFlows,
    getDeduplicatedBatchFlows,
    resourceItems,
    formatLangLabel,
    searchBoxHtml,
    bindSearchBox,
    bindRowActivation,
    openInMap,
    hasCodeViewer,
    openCode,
    shellArg,
    copyText,
  } = S;

  const allFiles = Array.isArray(files) ? files : [];
  const allNodes = Array.isArray(nodes) ? nodes : [];
  const allLinks = Array.isArray(links) ? links : [];
  const allRoutes = Array.isArray(routes) ? routes : [];
  const allScreens = Array.isArray(screens) ? screens : [];
  const allDatasets = Array.isArray(datasets) ? datasets : [];
  const allCodeMap = codeMap && typeof codeMap === 'object' ? codeMap : {};
  const allUniqueFlows = Array.isArray(uniqueFlows) ? uniqueFlows : [];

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

  // ---------- Domain Graph Index & Fallback Dossier Engine ----------
  function normalizeDomainId(raw) {
    const id = raw && typeof raw === 'object' ? (raw.id || '') : String(raw || '');
    return id.replace(/^n:/, '');
  }

  function getDomainNodes() {
    const areaNodes = allNodes.filter((n) => n && n.id && n.id.startsWith('area.'));
    return areaNodes.length
      ? areaNodes
      : allNodes.filter((n) => n && !n.parent && n.id && !n.id.startsWith('ext.'));
  }

  function buildDomainIndex() {
    const domainNodes = getDomainNodes();
    const domainNodeIds = new Set(domainNodes.map((n) => n.id));
    const nodeById = new Map(allNodes.filter((n) => n && n.id).map((n) => [n.id, n]));
    const nodeParent = new Map(allNodes.filter((n) => n && n.id).map((n) => [n.id, n.parent || '']));
    const rootDomain = (id) => {
      let cur = String(id || '').replace(/^n:/, '');
      let guard = 0;
      while (cur && !domainNodeIds.has(cur) && nodeParent.get(cur) && guard++ < 8) {
        cur = nodeParent.get(cur);
      }
      return cur;
    };

    const domainMembers = new Map();
    const domainFiles = new Map();
    const fileToDomain = new Map();
    const fileByPath = new Map();
    const fileByName = new Map();

    const addMember = (domId, ref) => {
      if (!domId) return;
      if (!domainMembers.has(domId)) domainMembers.set(domId, new Set());
      domainMembers.get(domId).add(ref);
    };

    for (const n of allNodes) {
      if (n && n.parent) addMember(rootDomain(n.id), 'n:' + n.id);
    }

    for (const f of allFiles) {
      if (!f || !f.p) continue;
      fileByPath.set(f.p, f);
      const stem = String(f.name || f.p.split('/').pop().replace(/\.[^.]+$/, '')).toUpperCase();
      if (stem && !fileByName.has(stem)) fileByName.set(stem, f.p);
      const top = rootDomain(f.n || f.parent || '');
      if (top) {
        addMember(top, 'f:' + f.p);
        if (domainNodeIds.has(top)) {
          fileToDomain.set(f.p, top);
          if (!domainFiles.has(top)) domainFiles.set(top, []);
          domainFiles.get(top).push(f);
        }
      }
    }

    return {
      domainNodes,
      domainNodeIds,
      nodeById,
      rootDomain,
      domainMembers,
      domainFiles,
      fileToDomain,
      fileByPath,
      fileByName,
    };
  }

  function findResourceItemFallback(name, nodeId, resItems) {
    const cleanName = String(name || '').trim();
    const up = cleanName.toUpperCase();
    const list = Array.isArray(resItems) ? resItems : [];
    if (nodeId) {
      const fullId = nodeId.startsWith('n:') ? nodeId : ('n:' + nodeId);
      const byId = list.find((it) => it && it.id === fullId);
      if (byId) return byId;
    }
    if (!up) return null;
    const exact = list.find((it) => it && String(it.name || '').toUpperCase() === up);
    if (exact) return exact;
    const suffix = '.' + up;
    return list.find((it) => it && (
      String(it.id || '').toUpperCase().endsWith(suffix)
      || String(it.name || '').toUpperCase().endsWith(suffix)
    )) || null;
  }

  function resolveMemberPath(raw, fileByPath, fileByName) {
    if (!raw) return '';
    if (typeof raw === 'object') {
      return resolveMemberPath(raw.path || raw.file || raw.ref || raw.p || raw.name || '', fileByPath, fileByName);
    }
    const clean = String(raw).replace(/^f:/, '').trim();
    if (!clean) return '';
    if (fileByPath.has(clean)) return clean;
    const stem = clean.split('/').pop().replace(/\.[^.]+$/, '').toUpperCase();
    return fileByName.get(stem) || '';
  }

  function isDataStoreNodeId(ref, nodeById) {
    const raw = String(ref || '');
    const id = raw.replace(/^n:/, '');
    if (!id) return false;
    if (id.startsWith('ext.datasets.') || id.startsWith('ext.db2.') || id.startsWith('ext.ims.')) return true;
    const node = nodeById.get(id);
    return Boolean(node && node.dataset);
  }

  function storeKindFromNodeId(ref, nodeById) {
    const id = String(ref || '').replace(/^n:/, '');
    if (id.startsWith('ext.db2.')) return 'DB2';
    if (id.startsWith('ext.ims.')) return 'IMS';
    const node = nodeById.get(id);
    if (node?.kind) return String(node.kind).toUpperCase();
    return 'VSAM';
  }

  function storeNameFromNodeId(ref, nodeById) {
    const id = String(ref || '').replace(/^n:/, '');
    const node = nodeById.get(id);
    if (node?.dataset) return String(node.dataset);
    if (node?.label) return String(node.label);
    return id.replace(/^ext\.(?:datasets|db2|ims)\./, '');
  }

  function parseAccessFlags(kindOrOps) {
    const txt = Array.isArray(kindOrOps)
      ? kindOrOps.join(' ').toUpperCase()
      : String(kindOrOps || '').toUpperCase();
    const isWrite = /\b(W|WRITE|WRITES|INSERT|UPDATE|DELETE|REWRITE|OUTPUT|EXTEND|CREATE|CREATES|I-O|IO|RW|READWRITE|MODIFY)\b/.test(txt);
    const isRead = /\b(R|READ|READS|SELECT|FETCH|GET|INPUT|I-O|IO|RW|READWRITE|LOOKUP|BROWSE|USES|DATA)\b/.test(txt) || !isWrite;
    return { isRead, isWrite };
  }

  function computeDomainDossierFallback(domainId, idx) {
    const {
      domainNodeIds,
      nodeById,
      rootDomain,
      domainMembers,
      domainFiles,
      fileToDomain,
      fileByPath,
      fileByName,
    } = idx;
    const node = nodeById.get(domainId) || null;
    const label = node?.label || domainId;
    const summary = node?.summary || node?.d || node?.description || ('Business area in ' + projectName);
    const members = (domainFiles.get(domainId) || []).slice();
    const memberPathSet = new Set(members.map((f) => f.p));
    const memberRefSet = domainMembers.get(domainId) || new Set();
    const loc = (node?.stats && typeof node.stats.loc === 'number')
      ? node.stats.loc
      : members.reduce((acc, f) => acc + (Number(f.loc) || 0), 0);

    // 1. Entry Points (Transactions, Screens, Batch)
    const txList = [];
    const seenTx = new Set();
    const screenByFile = new Map(allScreens.filter((s) => s && s.file).map((s) => [s.file, s]));
    for (const r of allRoutes) {
      if (!r) continue;
      const sc = r.f ? screenByFile.get(r.f) : null;
      const flowId = sc?.journey || (r.p ? 'tran.' + r.p : '');
      const fl = flowId ? S.flowById?.get?.(flowId) : null;
      const inDom = (r.f && memberPathSet.has(r.f))
        || (sc?.behind || []).some((b) => memberRefSet.has(b.id))
        || (fl?.steps || []).some((st) => st.ref === 'n:' + domainId || memberRefSet.has(st.ref));
      if (!inDom) continue;
      const code = r.p || r.path || sc?.url || '—';
      const key = `${code}|${r.f || ''}`;
      if (seenTx.has(key)) continue;
      seenTx.add(key);
      const kind = r.m === 'TRAN' ? 'cics' : ((r.m || '').toUpperCase().includes('IMS') ? 'ims' : 'cics');
      txList.push({
        code,
        desc: sc?.name || r.d || fileByPath.get(r.f)?.d || (r.f || '').split('/').pop() || '',
        file: r.f || sc?.file || '',
        kind,
        route: r,
      });
    }

    const screenList = [];
    const seenScreens = new Set();
    for (const s of allScreens) {
      if (!s) continue;
      const inDom = (s.file && memberPathSet.has(s.file))
        || (s.behind || []).some((b) => memberRefSet.has(b.id));
      if (!inDom) continue;
      const key = s.id || `${s.name || s.url || ''}|${s.file || ''}`;
      if (seenScreens.has(key)) continue;
      seenScreens.add(key);
      screenList.push({
        id: s.id || s.file || s.name || '',
        name: s.name || s.url || (s.file || '').split('/').pop() || 'Screen',
        entry: s.url || '',
        file: s.file || '',
        desc: s.description || '',
        raw: s,
      });
    }

    const batchFlows = typeof getDeduplicatedBatchFlows === 'function'
      ? getDeduplicatedBatchFlows()
      : allUniqueFlows.filter((f) => f && /^(job\.|chain\.|all\.job\.)/.test(f.id || ''));
    const batchList = [];
    const seenBatch = new Set();
    for (const fl of batchFlows) {
      if (!fl || !fl.id || seenBatch.has(fl.id)) continue;
      const inDom = (fl.about && memberPathSet.has(fl.about))
        || (fl.steps || []).some((st) => st.ref === 'n:' + domainId || memberRefSet.has(st.ref));
      if (!inDom) continue;
      seenBatch.add(fl.id);
      const jclPath = fl.about || (fl.steps?.[0]?.ref?.startsWith('f:') ? fl.steps[0].ref.slice(2) : '');
      batchList.push({
        id: fl.id,
        job: fl.id.replace(/^(all\.)?(job|chain)\./, ''),
        desc: (jclPath && fileByPath.get(jclPath)?.d) || fl.title || fl.description || '',
        file: jclPath,
        kind: fl.id.startsWith('chain.') ? 'chain' : 'job',
        steps: (fl.steps || []).length,
        flow: fl,
      });
    }

    // 2. Cross-Domain Boundaries (Inbound & Outbound)
    const resolveRefDomain = (ref) => {
      const s = String(ref || '');
      if (!s) return '';
      if (s.startsWith('f:')) return fileToDomain.get(s.slice(2)) || '';
      if (s.startsWith('n:')) {
        const nid = s.slice(2);
        if (nid.startsWith('ext.')) return '';
        const top = rootDomain(nid);
        return domainNodeIds.has(top) ? top : '';
      }
      return fileToDomain.get(s) || '';
    };
    const labelForRef = (ref) => {
      const s = String(ref || '');
      if (s.startsWith('f:')) {
        const p = s.slice(2);
        const f = fileByPath.get(p);
        return f?.name || p.split('/').pop() || p;
      }
      if (s.startsWith('n:')) {
        const nid = s.slice(2);
        return nodeById.get(nid)?.label || nid;
      }
      const f = fileByPath.get(s);
      return f?.name || s;
    };

    const inboundMap = new Map();
    const outboundMap = new Map();
    const seenBoundaryEdge = new Set();
    const recordCrossEdge = (fromRef, toRef, kind) => {
      const fromDom = resolveRefDomain(fromRef);
      const toDom = resolveRefDomain(toRef);
      if (!fromDom || !toDom || fromDom === toDom) return;
      if (fromDom !== domainId && toDom !== domainId) return;
      const normKind = String(kind || 'call').toUpperCase();
      const edgeKey = `${fromRef}|${toRef}|${normKind}`;
      if (seenBoundaryEdge.has(edgeKey)) return;
      seenBoundaryEdge.add(edgeKey);
      const pair = {
        from: labelForRef(fromRef),
        to: labelForRef(toRef),
        fromPath: String(fromRef).startsWith('f:') ? String(fromRef).slice(2) : '',
        toPath: String(toRef).startsWith('f:') ? String(toRef).slice(2) : '',
        kind: normKind,
      };
      if (toDom === domainId) {
        if (!inboundMap.has(fromDom)) inboundMap.set(fromDom, []);
        inboundMap.get(fromDom).push(pair);
      } else {
        if (!outboundMap.has(toDom)) outboundMap.set(toDom, []);
        outboundMap.get(toDom).push(pair);
      }
    };

    for (const l of allLinks) {
      if (!l || !l.a || !l.b) continue;
      recordCrossEdge(l.a, l.b, l.k || 'call');
    }
    for (const [srcPath, code] of Object.entries(allCodeMap)) {
      if (!code || typeof code !== 'object') continue;
      for (const c of code.calls || []) {
        const name = Array.isArray(c) ? c[0] : (c.name || c.target || '');
        const rawTgt = Array.isArray(c) ? c[2] : (c.target || '');
        const via = Array.isArray(c) ? (c[3] || 'CALL') : (c.via || 'CALL');
        const tgtPath = resolveMemberPath(rawTgt || name, fileByPath, fileByName);
        if (tgtPath) recordCrossEdge('f:' + srcPath, 'f:' + tgtPath, via);
      }
      for (const cp of code.copies || []) {
        const name = Array.isArray(cp) ? cp[0] : (cp.name || cp.target || '');
        const rawTgt = Array.isArray(cp) ? cp[2] : (cp.target || '');
        const tgtPath = resolveMemberPath(rawTgt || name, fileByPath, fileByName);
        if (tgtPath) recordCrossEdge('f:' + srcPath, 'f:' + tgtPath, 'INCLUDE');
      }
    }

    const toNeighborList = (map) => [...map.entries()]
      .map(([oid, pairs]) => ({
        id: oid,
        label: nodeById.get(oid)?.label || oid,
        count: pairs.length,
        pairs,
      }))
      .sort((a, b) => (b.count - a.count) || a.label.localeCompare(b.label));

    const inboundDomains = toNeighborList(inboundMap);
    const outboundDomains = toNeighborList(outboundMap);

    // 3. Data Ownership (Private vs. Shared Stores)
    const resItems = typeof resourceItems === 'function' ? resourceItems() : [];
    const storeAcc = new Map();
    const ensureStore = (name, kindHint, nodeId) => {
      const clean = String(name || '').trim();
      if (!clean) return null;
      const key = clean.toUpperCase();
      if (!storeAcc.has(key)) {
        const item = S.rel?.findResourceItem?.(clean, kindHint) || findResourceItemFallback(clean, nodeId, resItems);
        storeAcc.set(key, {
          name: item?.name || clean,
          kind: kindHint || item?.type || 'VSAM',
          item: item || null,
          nodeId: nodeId || item?.id || '',
          readers: new Set(),
          writers: new Set(),
          domains: new Set(),
        });
      } else {
        const cur = storeAcc.get(key);
        if (!cur.item) {
          cur.item = S.rel?.findResourceItem?.(clean, kindHint) || findResourceItemFallback(clean, nodeId, resItems);
        }
        if (kindHint && cur.kind === 'VSAM' && kindHint !== 'VSAM') cur.kind = kindHint;
      }
      return storeAcc.get(key);
    };

    const addStoreAccess = (entry, memberPath, isRead, isWrite) => {
      if (!entry || !memberPath) return;
      const dom = fileToDomain.get(memberPath);
      if (isRead) entry.readers.add(memberPath);
      if (isWrite) entry.writers.add(memberPath);
      if (dom) entry.domains.add(dom);
    };

    for (const d of allDatasets) {
      if (!d || !d.name) continue;
      const kind = String(d.kind || '').toUpperCase().includes('DB2')
        ? 'DB2'
        : String(d.kind || '').toUpperCase().includes('IMS')
          ? 'IMS'
          : (d.cics_files?.length || String(d.kind || '').toUpperCase().includes('CICS'))
            ? 'CICS'
            : 'VSAM';
      const dsNode = allNodes.find((n) => n && n.dataset === d.name);
      const entry = ensureStore(d.name, kind, dsNode ? ('n:' + dsNode.id) : '');
      for (const r of d.readers || []) {
        addStoreAccess(entry, resolveMemberPath(r, fileByPath, fileByName), true, false);
      }
      for (const w of d.writers || []) {
        addStoreAccess(entry, resolveMemberPath(w, fileByPath, fileByName), false, true);
      }
    }

    for (const l of allLinks) {
      if (!l || !l.a || !l.b) continue;
      const aStore = isDataStoreNodeId(l.a, nodeById);
      const bStore = isDataStoreNodeId(l.b, nodeById);
      if (bStore && !aStore) {
        const memberPath = resolveMemberPath(l.a, fileByPath, fileByName);
        if (!memberPath) continue;
        const entry = ensureStore(storeNameFromNodeId(l.b, nodeById), storeKindFromNodeId(l.b, nodeById), l.b);
        const { isRead, isWrite } = parseAccessFlags(l.k);
        addStoreAccess(entry, memberPath, isRead, isWrite);
      } else if (aStore && !bStore) {
        const memberPath = resolveMemberPath(l.b, fileByPath, fileByName);
        if (!memberPath) continue;
        const entry = ensureStore(storeNameFromNodeId(l.a, nodeById), storeKindFromNodeId(l.a, nodeById), l.a);
        const { isRead, isWrite } = parseAccessFlags(l.k);
        addStoreAccess(entry, memberPath, isRead, isWrite);
      }
    }

    for (const [srcPath, code] of Object.entries(allCodeMap)) {
      if (!code || typeof code !== 'object' || !fileToDomain.has(srcPath)) continue;
      for (const d of code.data || []) {
        const name = Array.isArray(d) ? d[0] : (d?.name || d?.store || '');
        const kindHint = Array.isArray(d) ? (d[1] || '') : (d?.kind || '');
        const ops = Array.isArray(d) ? (d[2] || '') : (d?.access || d?.ops || d?.mode || '');
        if (!name) continue;
        const entry = ensureStore(name, kindHint ? String(kindHint).toUpperCase() : '', '');
        const { isRead, isWrite } = parseAccessFlags(ops);
        addStoreAccess(entry, srcPath, isRead, isWrite);
      }
    }

    const privateStores = [];
    const sharedStores = [];
    for (const entry of storeAcc.values()) {
      if (!entry.domains.has(domainId)) continue;
      const otherIds = [...entry.domains].filter((oid) => oid !== domainId);
      const record = {
        name: entry.name,
        item: entry.item,
        kind: entry.kind,
        readers: [...entry.readers],
        writers: [...entry.writers],
      };
      if (!otherIds.length) {
        privateStores.push(record);
      } else {
        sharedStores.push({
          ...record,
          otherDomains: otherIds
            .map((oid) => ({ id: oid, label: nodeById.get(oid)?.label || oid }))
            .sort((a, b) => a.label.localeCompare(b.label)),
        });
      }
    }
    privateStores.sort((a, b) => a.name.localeCompare(b.name));
    sharedStores.sort((a, b) => (b.otherDomains.length - a.otherDomains.length) || a.name.localeCompare(b.name));

    return {
      id: domainId,
      label,
      summary,
      members,
      loc,
      entryPoints: {
        transactions: txList,
        screens: screenList,
        batch: batchList,
      },
      inboundDomains,
      outboundDomains,
      privateStores,
      sharedStores,
    };
  }

  function formatPairEndpoint(val, fileByPath) {
    if (!val) return '';
    if (typeof val === 'object') {
      return String(val.label || val.name || (val.path ? val.path.split('/').pop() : '') || '');
    }
    const str = String(val);
    const clean = str.startsWith('f:') ? str.slice(2) : str;
    if (fileByPath.has(clean)) {
      const f = fileByPath.get(clean);
      return f?.name || clean.split('/').pop() || clean;
    }
    if (str.startsWith('f:')) {
      return clean.split('/').pop() || clean;
    }
    return str;
  }

  function getDomainDossier(rawDomainId) {
    const domainId = normalizeDomainId(rawDomainId);
    const idx = buildDomainIndex();
    const resItems = typeof resourceItems === 'function' ? resourceItems() : [];
    const relResult = typeof S.rel?.domainDossier === 'function' ? S.rel.domainDossier(domainId) : null;
    const raw = (relResult && typeof relResult === 'object') ? relResult : computeDomainDossierFallback(domainId, idx);

    const node = idx.nodeById.get(domainId) || null;
    const members = Array.isArray(raw.members) ? raw.members : (idx.domainFiles.get(domainId) || []);
    const loc = Number.isFinite(Number(raw.loc))
      ? Number(raw.loc)
      : members.reduce((acc, f) => acc + (Number(f?.loc) || 0), 0);
    const ep = raw.entryPoints || {};

    const normalizeNeighbors = (arr) => (Array.isArray(arr) ? arr : []).map((nb) => {
      const pairs = Array.isArray(nb.pairs) ? nb.pairs.map((p) => ({
        from: formatPairEndpoint(p.from, idx.fileByPath),
        to: formatPairEndpoint(p.to, idx.fileByPath),
        kind: String(p.kind || 'CALL').toUpperCase(),
      })) : [];
      return {
        id: normalizeDomainId(nb.id),
        label: nb.label || idx.nodeById.get(normalizeDomainId(nb.id))?.label || normalizeDomainId(nb.id),
        count: Number.isFinite(Number(nb.count)) ? Number(nb.count) : pairs.length,
        pairs,
      };
    });

    const normalizeStores = (arr, isShared) => (Array.isArray(arr) ? arr : []).map((st) => {
      const item = st.item || S.rel?.findResourceItem?.(st.name, st.kind) || findResourceItemFallback(st.name, '', resItems);
      const otherDomains = isShared
        ? (Array.isArray(st.otherDomains) ? st.otherDomains : []).map((od) => {
            const oid = normalizeDomainId(od);
            return {
              id: oid,
              label: (od && typeof od === 'object' && od.label) || idx.nodeById.get(oid)?.label || oid,
            };
          }).filter((od) => od.id)
        : [];
      return {
        name: st.name || item?.name || 'Store',
        item: item || null,
        kind: String(st.kind || item?.type || 'DATA').toUpperCase(),
        readers: Array.isArray(st.readers) ? st.readers : [],
        writers: Array.isArray(st.writers) ? st.writers : [],
        readersCount: Array.isArray(st.readers) ? st.readers.length : (Number(st.readers) || 0),
        writersCount: Array.isArray(st.writers) ? st.writers.length : (Number(st.writers) || 0),
        otherDomains,
      };
    });

    return {
      id: domainId,
      label: raw.label || node?.label || domainId,
      summary: raw.summary || node?.summary || node?.d || node?.description || ('Business area in ' + projectName),
      members,
      loc,
      entryPoints: {
        transactions: Array.isArray(ep.transactions) ? ep.transactions : [],
        screens: Array.isArray(ep.screens) ? ep.screens : [],
        batch: Array.isArray(ep.batch) ? ep.batch : [],
      },
      inboundDomains: normalizeNeighbors(raw.inboundDomains),
      outboundDomains: normalizeNeighbors(raw.outboundDomains),
      privateStores: normalizeStores(raw.privateStores, false),
      sharedStores: normalizeStores(raw.sharedStores, true),
    };
  }

  function storeLineageArgs(st) {
    const it = st.item || null;
    if (it) {
      const db = it.type === 'IMS' ? it.devres?.schema?.database : '';
      const nm = db ? `${db}.${it.name}` : (it.name || st.name);
      const kd = it.dataset ? 'dataset' : (it.type === 'DB2' ? 'db2_table' : (it.type === 'IMS' ? 'ims_segment' : 'dataset'));
      return [nm, kd];
    }
    const up = String(st.kind || '').toUpperCase();
    const kd = up.includes('DB2') ? 'db2_table' : (up.includes('IMS') ? 'ims_segment' : 'dataset');
    return [st.name, kd];
  }

  function openMemberDetail(f, returnFn, backLabel) {
    if (!f || !f.p) return;
    if (typeof S.renderProgramDetail === 'function') {
      S.renderProgramDetail(
        {
          path: f.p,
          name: f.name || f.p.split('/').pop(),
          lang: (f.l || f.kind || '').toUpperCase(),
          desc: f.d || '',
          loc: Number(f.loc) || 0,
        },
        returnFn,
        backLabel,
      );
    } else {
      openInMap('f:' + f.p);
    }
  }

  // ---------- View: Domain Dossier Detail ----------
  function renderDomainDetail(domainId, returnFn, backLabel = 'Back to Domains') {
    const main = S.main;
    if (!main) return;
    main.scrollTop = 0;

    const dossier = getDomainDossier(domainId);
    const cvEnabled = hasCodeViewer();
    const isLiveServer = Boolean(getLiveServer());
    const sliceEnabled = cvEnabled && isLiveServer;
    const goBack = typeof returnFn === 'function' ? returnFn : renderDomains;
    const backToHere = () => renderDomainDetail(dossier.id, goBack, backLabel);
    const backToDomainLabel = 'Back to ' + dossier.label;

    const txList = dossier.entryPoints.transactions;
    const scList = dossier.entryPoints.screens;
    const batchList = dossier.entryPoints.batch;
    const entryCount = txList.length + scList.length + batchList.length;

    const neighborIds = new Set([
      ...dossier.inboundDomains.map((d) => d.id),
      ...dossier.outboundDomains.map((d) => d.id),
    ]);
    const fileByPath = new Map(allFiles.filter((f) => f && f.p).map((f) => [f.p, f]));

    const kpis = [
      { key: 'members', label: 'Members', value: dossier.members.length.toLocaleString() },
      { key: 'loc', label: 'Total LOC', value: dossier.loc.toLocaleString() },
      { key: 'entries', label: 'Entry Points', value: entryCount.toLocaleString() },
      { key: 'private', label: 'Private Stores', value: dossier.privateStores.length.toLocaleString(), tone: 'green' },
      { key: 'shared', label: 'Shared Stores', value: dossier.sharedStores.length.toLocaleString(), tone: dossier.sharedStores.length ? 'peach' : 'muted' },
      { key: 'neighbors', label: 'Neighbor Domains', value: neighborIds.size.toLocaleString(), tone: neighborIds.size ? 'blue' : 'muted' },
    ];

    const renderBoundaryColumn = (idAttr, title, list, emptyText, dir) => `
      <div class="zl-dossier-panel" id="${hk(idAttr)}" style="background:var(--frappe-mantle);border:1px solid var(--hair);border-radius:10px;padding:16px;">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:12px;">
          <h3 style="margin:0;font-size:13px;font-weight:600;color:var(--frappe-text);">${h(title)} (${list.length})</h3>
          <span class="zl-badge ${dir === 'in' ? 'blue' : 'peach'}">${dir === 'in' ? 'Inbound' : 'Outbound'}</span>
        </div>
        ${list.length ? `
          <div class="zl-dossier-neighbor-list" style="display:flex;flex-direction:column;gap:10px;">
            ${list.map((nb) => `
              <div class="zl-dossier-neighbor-card" role="button" tabindex="0" data-domain-jump="${hk(nb.id)}" style="background:var(--frappe-base);border:1px solid var(--hair-2);border-radius:8px;padding:10px 12px;cursor:pointer;">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:${nb.pairs.length ? '6px' : '0'};">
                  <strong style="font-size:13px;color:var(--frappe-text);">${h(nb.label)}</strong>
                  <div style="display:inline-flex;align-items:center;gap:6px;flex-shrink:0;">
                    <span class="zl-badge muted">${nb.count} ${nb.count === 1 ? 'link' : 'links'}</span>
                    <span class="zl-mono" style="font-size:11px;color:var(--frappe-lavender);">Inspect →</span>
                  </div>
                </div>
                ${nb.pairs.length ? `
                  <div style="display:flex;flex-direction:column;gap:4px;">
                    ${nb.pairs.slice(0, 4).map((p) => `
                      <div class="zl-mono" style="font-size:11.5px;color:var(--frappe-subtext1);display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                        <span>${h(p.from)}</span>
                        <span style="color:var(--frappe-subtext0);">→</span>
                        <span>${h(p.to)}</span>
                        <span class="zl-badge muted" style="font-size:10px;padding:1px 5px;">${h(p.kind)}</span>
                      </div>
                    `).join('')}
                    ${nb.pairs.length > 4 ? `<div class="zl-cell-muted" style="font-size:11px;">+${nb.pairs.length - 4} more</div>` : ''}
                  </div>
                ` : ''}
              </div>
            `).join('')}
          </div>
        ` : `<div class="zl-cell-muted" style="font-size:12.5px;">${h(emptyText)}</div>`}
      </div>
    `;

    const renderStoreList = (stores, group) => {
      if (!stores.length) {
        return `<div class="zl-cell-muted" style="font-size:12.5px;">${group === 'private'
          ? 'No private data stores exclusively owned by this domain.'
          : 'No data stores are shared with other domains.'}</div>`;
      }
      return `
        <div class="zl-table-scroll zl-table-compact">
          <div class="zl-table-body">
            ${stores.map((st, idx) => {
              const rwParts = [];
              if (st.readersCount) rwParts.push(`${st.readersCount} ${st.readersCount === 1 ? 'reader' : 'readers'}`);
              if (st.writersCount) rwParts.push(`${st.writersCount} ${st.writersCount === 1 ? 'writer' : 'writers'}`);
              const rwText = rwParts.join(' · ') || 'Referenced';
              const sharedChips = group === 'shared' && st.otherDomains.length
                ? `<div class="zl-dossier-shared-chips" style="display:flex;flex-wrap:wrap;gap:4px;margin-top:4px;">
                    ${st.otherDomains.map((od) => `<button type="button" class="zl-copy-btn" data-domain-jump="${hk(od.id)}" data-stop-row="1" title="Inspect ${hk(od.label)} domain">${h(od.label)}</button>`).join('')}
                  </div>`
                : '';
              const [linName, linKind] = storeLineageArgs(st);
              return `
                <div class="zl-row zl-dossier-store-row" role="button" tabindex="0" data-store-group="${hk(group)}" data-store-idx="${idx}">
                  <div class="zl-col-4">
                    <div class="zl-mono zl-cell-title zl-trunc" title="${hk(st.name)}">${h(st.name)}</div>
                    ${sharedChips}
                  </div>
                  <div class="zl-col-3" style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                    <span class="zl-badge ${group === 'private' ? 'green' : 'peach'}">${group === 'private' ? 'Private' : 'Shared'}</span>
                    <span class="zl-badge muted">${h(st.kind)}</span>
                  </div>
                  <div class="zl-col-3 zl-mono zl-cell-muted">${h(rwText)}</div>
                  <div class="zl-col-2 zl-right" style="display:flex;align-items:center;justify-content:flex-end;gap:6px;">
                    <button type="button" class="zl-copy-btn" data-domain-lineage="${hk(linName)}" data-domain-lineage-kind="${hk(linKind)}" data-stop-row="1" title="Open data lineage for ${hk(st.name)}">Lineage</button>
                  </div>
                </div>
              `;
            }).join('')}
          </div>
        </div>
      `;
    };

    const langCounts = new Map([['ALL', dossier.members.length]]);
    for (const f of dossier.members) {
      const lang = String(f.l || f.kind || 'OTHER').toUpperCase();
      langCounts.set(lang, (langCounts.get(lang) || 0) + 1);
    }
    const memberLangs = ['ALL', ...[...langCounts.keys()].filter((k) => k !== 'ALL').sort()];

    main.innerHTML = `
      <div class="zl-page zl-dossier-page" data-domain-id="${hk(dossier.id)}">
        <div class="zl-detail-actions">
          <button type="button" class="zl-back-btn" id="zl-domain-back">← ${h(backLabel)}</button>
          <div class="zl-detail-actions-right">
            ${sliceEnabled ? `<button type="button" class="zl-back-btn" id="zl-domain-planner">${ICONS.layers}<span>Extraction Planner</span></button>` : ''}
            <button type="button" class="zl-back-btn" id="zl-domain-neighborhood">${ICONS.lineage}<span>Neighborhood</span></button>
            <button type="button" class="zl-back-btn" id="zl-domain-path">${ICONS.swap_horiz}<span>Find Path</span></button>
            <button type="button" class="zl-back-btn" id="zl-domain-map">Open in map →</button>
          </div>
        </div>

        <header class="zl-page-hdr">
          <div style="width:100%;">
            <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:6px;">
              <h1>${h(dossier.label)}</h1>
              <span class="zl-badge muted zl-mono">${h(dossier.id)}</span>
            </div>
            <p>${h(dossier.summary)}</p>
            <div class="zl-dossier-kpis" id="zl-domain-kpis" style="display:flex;flex-wrap:wrap;gap:10px;margin-top:16px;">
              ${kpis.map((k) => `
                <div class="zl-dossier-kpi" data-kpi="${hk(k.key)}" style="background:var(--frappe-mantle);border:1px solid var(--hair);border-radius:8px;padding:8px 14px;display:flex;flex-direction:column;gap:2px;min-width:110px;">
                  <span class="zl-mono zl-dossier-kpi-val" style="font-size:17px;font-weight:600;color:${k.tone === 'green' ? 'var(--frappe-green)' : (k.tone === 'peach' ? 'var(--frappe-peach)' : (k.tone === 'blue' ? 'var(--frappe-blue)' : 'var(--frappe-text)'))};">${h(k.value)}</span>
                  <span class="zl-dossier-kpi-lbl" style="font-size:11px;color:var(--frappe-subtext0);text-transform:uppercase;letter-spacing:0.04em;">${h(k.label)}</span>
                </div>
              `).join('')}
            </div>
          </div>
        </header>

        <section class="zl-detail-sec" id="zl-domain-entries">
          <h2>Entry Points (${entryCount})</h2>
          ${entryCount ? `
            <div class="zl-dossier-entries-grid" style="display:flex;flex-wrap:wrap;gap:10px;">
              ${txList.map((tx, idx) => {
                const code = tx.code || tx.label || tx.p || tx.id || '—';
                const desc = tx.desc || tx.d || '';
                const txKindRaw = String(tx.kind || tx.route?.m || 'TRAN').toUpperCase();
                return `
                  <button type="button" class="zl-dossier-entry-chip" data-entry-kind="tx" data-entry-idx="${idx}" style="display:inline-flex;align-items:center;gap:8px;padding:8px 12px;border-radius:8px;border:1px solid var(--hair-2);background:var(--frappe-mantle);color:var(--frappe-text);cursor:pointer;text-align:left;font-family:inherit;">
                    <span class="zl-badge blue">${h(txKindRaw.includes('IMS') ? 'IMS' : 'TRAN')}</span>
                    <span class="zl-mono" style="font-weight:600;">${h(code)}</span>
                    ${desc ? `<span class="zl-cell-muted zl-trunc" style="max-width:220px;">${h(desc)}</span>` : ''}
                  </button>
                `;
              }).join('')}
              ${scList.map((sc, idx) => {
                const name = sc.name || sc.label || sc.entry || sc.url || 'Screen';
                const sub = sc.entry && sc.entry !== name ? sc.entry : (sc.desc || '');
                return `
                  <button type="button" class="zl-dossier-entry-chip" data-entry-kind="screen" data-entry-idx="${idx}" style="display:inline-flex;align-items:center;gap:8px;padding:8px 12px;border-radius:8px;border:1px solid var(--hair-2);background:var(--frappe-mantle);color:var(--frappe-text);cursor:pointer;text-align:left;font-family:inherit;">
                    <span class="zl-badge green">SCREEN</span>
                    <span class="zl-mono" style="font-weight:600;">${h(name)}</span>
                    ${sub ? `<span class="zl-cell-muted zl-trunc" style="max-width:220px;">${h(sub)}</span>` : ''}
                  </button>
                `;
              }).join('')}
              ${batchList.map((b, idx) => {
                const job = b.job || b.label || String(b.id || '').replace(/^(all\.)?(job|chain)\./, '') || 'Job';
                const desc = b.desc || '';
                return `
                  <button type="button" class="zl-dossier-entry-chip" data-entry-kind="batch" data-entry-idx="${idx}" style="display:inline-flex;align-items:center;gap:8px;padding:8px 12px;border-radius:8px;border:1px solid var(--hair-2);background:var(--frappe-mantle);color:var(--frappe-text);cursor:pointer;text-align:left;font-family:inherit;">
                    <span class="zl-badge peach">${h(b.kind === 'chain' ? 'CHAIN' : 'BATCH')}</span>
                    <span class="zl-mono" style="font-weight:600;">${h(job)}</span>
                    ${desc ? `<span class="zl-cell-muted zl-trunc" style="max-width:220px;">${h(desc)}</span>` : ''}
                  </button>
                `;
              }).join('')}
            </div>
          ` : '<div class="zl-cell-muted" style="font-size:13px;">No direct transactions, screens, or batch jobs enter this domain.</div>'}
        </section>

        <section class="zl-detail-sec" id="zl-domain-boundaries">
          <h2>Cross-Domain Boundaries</h2>
          <div class="zl-dossier-grid-2" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:16px;">
            ${renderBoundaryColumn('zl-domain-inbound', 'Inbound from Neighboring Domains', dossier.inboundDomains, 'No other domains call into this domain.', 'in')}
            ${renderBoundaryColumn('zl-domain-outbound', 'Outbound to Neighboring Domains', dossier.outboundDomains, 'This domain does not call out to other domains.', 'out')}
          </div>
        </section>

        <section class="zl-detail-sec" id="zl-domain-data">
          <h2>Data Ownership (Private vs. Shared Stores)</h2>
          <div style="display:flex;flex-direction:column;gap:18px;">
            <div id="zl-domain-private-stores">
              <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px;">
                <span class="zl-badge green">Private Stores (${dossier.privateStores.length})</span>
                <span class="zl-cell-muted" style="font-size:12px;">Accessed only by members of ${h(dossier.label)}</span>
              </div>
              ${renderStoreList(dossier.privateStores, 'private')}
            </div>
            <div id="zl-domain-shared-stores">
              <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px;">
                <span class="zl-badge peach">Shared Stores (${dossier.sharedStores.length})</span>
                <span class="zl-cell-muted" style="font-size:12px;">Also accessed by neighboring domains (coupling boundary)</span>
              </div>
              ${renderStoreList(dossier.sharedStores, 'shared')}
            </div>
          </div>
        </section>

        <section class="zl-detail-sec" id="zl-domain-members">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:12px;">
            <h2 style="margin:0;">Member Programs &amp; Files (${dossier.members.length})</h2>
            ${searchBoxHtml('zl-domain-member-search', 'Filter members by name, path, or description...')}
          </div>
          ${memberLangs.length > 2 ? `
            <div class="zl-filter-bar" id="zl-domain-member-langs" style="padding:0 0 12px;">
              ${memberLangs.map((lang) => `<button type="button" class="zl-filter-pill ${lang === 'ALL' ? 'active' : ''}" aria-pressed="${lang === 'ALL' ? 'true' : 'false'}" data-member-lang="${hk(lang)}">${h(formatLangLabel(lang, true))} (${langCounts.get(lang)})</button>`).join('')}
            </div>
          ` : ''}
          <div class="zl-table-scroll zl-table-compact">
            <div class="zl-table-hdr">
              <div class="zl-col-4">Member</div>
              <div class="zl-col-2">Type</div>
              <div class="zl-col-4">Description</div>
              <div class="zl-col-2 zl-right">LOC · Action</div>
            </div>
            <div class="zl-table-body" id="zl-domain-members-body"></div>
          </div>
          <div class="zl-empty" id="zl-domain-members-empty" hidden>No members match your filter.</div>
        </section>
      </div>
    `;

    // Wire top action bar
    document.getElementById('zl-domain-back')?.addEventListener('click', () => goBack());
    document.getElementById('zl-domain-map')?.addEventListener('click', () => openInMap('n:' + dossier.id));
    document.getElementById('zl-domain-neighborhood')?.addEventListener('click', () => {
      window.ZL_OPEN_NEIGHBORHOOD?.('n:' + dossier.id);
    });
    document.getElementById('zl-domain-path')?.addEventListener('click', () => {
      window.ZL_OPEN_CONNECTIONS?.('n:' + dossier.id);
    });
    document.getElementById('zl-domain-planner')?.addEventListener('click', () => {
      sliceState.open = true;
      renderDomains();
    });

    // Wire Entry Point clicks
    main.querySelectorAll('[data-entry-kind]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const kind = btn.dataset.entryKind;
        const idxNum = Number(btn.dataset.entryIdx);
        if (kind === 'tx') {
          const tx = txList[idxNum];
          if (!tx) return;
          const target = tx.code || tx.label || tx.p || tx.id || tx;
          if (typeof S.renderTransactionDetail === 'function') {
            S.renderTransactionDetail(target, backToHere, backToDomainLabel);
          } else if (tx.file && fileByPath.has(tx.file)) {
            openMemberDetail(fileByPath.get(tx.file), backToHere, backToDomainLabel);
          } else {
            openInMap(tx.file ? 'f:' + tx.file : 'n:' + dossier.id);
          }
        } else if (kind === 'screen') {
          const sc = scList[idxNum];
          if (!sc) return;
          const rawSc = sc.raw || sc.screen || sc;
          if (typeof S.renderScreenDetail === 'function' && rawSc?.bms_maps?.length) {
            const screenItem = {
              id: sc.id || sc.file || sc.name,
              name: sc.name || sc.label || sc.entry || 'Screen',
              entry: sc.entry || sc.url || '—',
              prog: (sc.file || '').split('/').pop().replace(/\.[^.]+$/, ''),
              file: sc.file || '',
              desc: sc.desc || rawSc.description || '',
              fullDesc: sc.desc || rawSc.description || '',
              tags: Array.isArray(rawSc.tags) ? rawSc.tags : [],
              raw: rawSc,
            };
            S.renderScreenDetail(screenItem, [screenItem], backToHere);
          } else {
            openInMap(sc.file ? 'f:' + sc.file : 'n:' + dossier.id);
          }
        } else if (kind === 'batch') {
          const b = batchList[idxNum];
          if (!b) return;
          const target = b.id || b.flow?.id || b.job || b;
          if (typeof S.renderBatchDetail === 'function') {
            S.renderBatchDetail(target, backToHere, backToDomainLabel);
          } else if (b.id && typeof S.playInMap === 'function') {
            S.playInMap(b.id);
          } else {
            openInMap(b.file ? 'f:' + b.file : 'n:' + dossier.id);
          }
        }
      });
    });

    // Wire Neighbor Domain jumps (boundary cards + shared store domain chips)
    bindRowActivation(main, '.zl-dossier-neighbor-card', (card) => {
      const targetId = card.dataset.domainJump;
      if (targetId) renderDomainDetail(targetId, backToHere, backToDomainLabel);
    });
    main.querySelectorAll('button[data-domain-jump]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const targetId = btn.dataset.domainJump;
        if (targetId) renderDomainDetail(targetId, backToHere, backToDomainLabel);
      });
    });

    // Wire Store clicks & Lineage buttons
    bindRowActivation(main, '.zl-dossier-store-row', (row) => {
      const grp = row.dataset.storeGroup;
      const idxNum = Number(row.dataset.storeIdx);
      const st = grp === 'private' ? dossier.privateStores[idxNum] : dossier.sharedStores[idxNum];
      if (!st) return;
      if (st.item && typeof S.renderResourceDetail === 'function') {
        S.renderResourceDetail(st.item, backToHere, backToDomainLabel);
      } else {
        const [linName, linKind] = storeLineageArgs(st);
        window.ZL_OPEN_LINEAGE?.(linName, linKind);
      }
    });
    main.querySelectorAll('[data-domain-lineage]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const nm = btn.dataset.domainLineage || '';
        const kd = btn.dataset.domainLineageKind || undefined;
        if (nm) window.ZL_OPEN_LINEAGE?.(nm, kd);
      });
    });

    // Wire searchable/filterable Member Programs & Files table
    let activeLang = 'ALL';
    let memberQuery = '';
    const membersBody = document.getElementById('zl-domain-members-body');
    const membersEmpty = document.getElementById('zl-domain-members-empty');
    const sortedMembers = dossier.members.slice().sort((a, b) => {
      const na = String(a.name || a.p || '');
      const nb = String(b.name || b.p || '');
      return na.localeCompare(nb);
    });

    const paintMembers = () => {
      if (!membersBody) return;
      const q = memberQuery.trim().toLowerCase();
      const filtered = sortedMembers.filter((f) => {
        const lang = String(f.l || f.kind || 'OTHER').toUpperCase();
        if (activeLang !== 'ALL' && lang !== activeLang) return false;
        if (!q) return true;
        const hay = `${f.name || ''} ${f.p || ''} ${f.d || ''} ${lang}`.toLowerCase();
        return hay.includes(q);
      });

      if (!filtered.length) {
        membersBody.innerHTML = '';
        if (membersEmpty) membersEmpty.hidden = false;
        return;
      }
      if (membersEmpty) membersEmpty.hidden = true;
      membersBody.innerHTML = filtered.map((f) => {
        const name = f.name || (f.p || '').split('/').pop();
        const lang = String(f.l || f.kind || 'OTHER').toUpperCase();
        const locNum = Number(f.loc) || 0;
        const codeBtn = cvEnabled
          ? `<button type="button" class="zl-inline-code-btn" data-domain-member-code="${hk(f.p)}" data-domain-member-label="${hk(name)}" data-stop-row="1" title="View source of ${hk(name)}" aria-label="View source of ${hk(name)}">${ICONS.code}</button>`
          : '';
        return `
          <div class="zl-row zl-domain-member-row" role="button" tabindex="0" data-member-path="${hk(f.p)}">
            <div class="zl-col-4">
              <div class="zl-mono zl-cell-title zl-trunc" title="${hk(name)}">${h(name)}</div>
              <div class="zl-cell-sub zl-trunc" title="${hk(f.p)}">${h(f.p)}</div>
            </div>
            <div class="zl-col-2"><span class="zl-badge ${lang === 'COBOL' ? '' : 'blue'}">${h(formatLangLabel(lang))}</span></div>
            <div class="zl-col-4 zl-cell-muted zl-trunc" title="${hk(f.d || '')}">${h(f.d || '—')}</div>
            <div class="zl-col-2 zl-right zl-mono zl-cell-muted" style="display:flex;align-items:center;justify-content:flex-end;gap:6px;">
              <span>${locNum ? locNum.toLocaleString() : '—'}</span>
              ${codeBtn}
            </div>
          </div>
        `;
      }).join('');

      bindRowActivation(membersBody, '.zl-domain-member-row', (row) => {
        const f = fileByPath.get(row.dataset.memberPath || '');
        if (f) openMemberDetail(f, backToHere, backToDomainLabel);
      });
      membersBody.querySelectorAll('[data-domain-member-code]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          openCode(btn.dataset.domainMemberCode || '', { label: btn.dataset.domainMemberLabel || '' });
        });
      });
    };

    bindSearchBox('zl-domain-member-search', (val) => {
      memberQuery = val;
      paintMembers();
    });
    main.querySelectorAll('#zl-domain-member-langs [data-member-lang]').forEach((pill) => {
      pill.addEventListener('click', () => {
        activeLang = pill.dataset.memberLang || 'ALL';
        main.querySelectorAll('#zl-domain-member-langs [data-member-lang]').forEach((p) => {
          const on = p.dataset.memberLang === activeLang;
          p.classList.toggle('active', on);
          p.setAttribute('aria-pressed', String(on));
        });
        paintMembers();
      });
    });

    paintMembers();
  }

  // ---------- View: Domains ----------
  function renderDomains() {
    const main = S.main;
    if (!main) return;
    const cvEnabled = hasCodeViewer();
    const isLiveServer = Boolean(getLiveServer());
    const sliceEnabled = cvEnabled && isLiveServer;

    const idx = buildDomainIndex();
    const { domainNodes, domainMembers, domainFiles } = idx;

    const items = domainNodes.map((n) => {
      const memberSet = domainMembers.get(n.id) || new Set();
      const childFilesCount = (domainFiles.get(n.id) || []).length;
      const members = (n.stats && typeof n.stats.files === 'number')
        ? n.stats.files
        : allNodes.filter((c) => c.parent === n.id).length + childFilesCount;
      const loc = (n.stats && typeof n.stats.loc === 'number')
        ? n.stats.loc
        : (domainFiles.get(n.id) || []).reduce((acc, f) => acc + (Number(f.loc) || 0), 0);
      const nFlows = allUniqueFlows.filter((fl) => (fl.steps || []).some((s) => s.ref === 'n:' + n.id || memberSet.has(s.ref))).length;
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
            ${searchBoxHtml('zl-domain-filter', 'Search domains or summaries...')}
          </div>
        </header>
        ${sliceEnabled ? `<section class="zl-slice-panel" id="zl-slice-panel" aria-label="Extraction Planner" ${sliceState.open ? '' : 'hidden'}></section>` : ''}
        <section class="zl-domain-grid" id="zl-domain-grid">
          ${items.map((it) => {
            const parts = [`${it.members} ${it.members === 1 ? 'member' : 'members'}`];
            if (it.loc) parts.push(`${it.loc.toLocaleString()} LOC`);
            if (it.flows) parts.push(`${it.flows} ${it.flows === 1 ? 'flow' : 'flows'}`);
            return `
            <div class="zl-domain-card" role="button" tabindex="0" data-id="${hk(it.id)}" data-search="${hk((it.label + ' ' + it.desc).toLowerCase())}" title="Click to inspect ${hk(it.label)} domain dossier">
              <div>
                <div style="display:flex;justify-content:space-between;align-items:baseline;gap:8px;">
                  <h2>${h(it.label)}</h2>
                  <button type="button" class="zl-copy-btn zl-domain-map-btn" data-domain-map="${hk(it.id)}" data-stop-row="1" title="Open ${hk(it.label)} in the map" aria-label="Open ${hk(it.label)} in the map" style="flex-shrink:0;">Map →</button>
                </div>
                <p title="${hk(it.desc)}">${h(it.desc)}</p>
              </div>
              <span class="zl-domain-meta">${parts.map((pt, idx) => `<span class="zl-meta-part">${idx ? '· ' : ''}${h(pt)}</span>`).join('')}</span>
            </div>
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
    bindRowActivation(main, '.zl-domain-card', (c) => {
      if (c.dataset.id) renderDomainDetail(c.dataset.id, renderDomains, 'Back to Domains');
    });
    main.querySelectorAll('[data-domain-map]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const id = btn.dataset.domainMap;
        if (id) openInMap('n:' + id);
      });
    });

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
        if (!sliceState.report && !sliceState.loading) {
          loadSlices(sliceState.groupBy);
        } else {
          paintSlicePanel();
        }
      }
    }
  }

  S.renderDomainDetail = renderDomainDetail;
  S.registerView('domains', renderDomains);
})();
