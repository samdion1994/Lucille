// lucille: Stitch shell Metrics view (10 scan-backed cards).
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;
  const {
    SC,
    G,
    h,
    hk,
    projectName,
    ICONS,
    files,
    nodes,
    links,
    routes,
    datasets,
    screens,
    codeMap,
    uniqueFlows,
    getDeduplicatedBatchFlows,
    resourceItems,
    bindRowActivation,
    openInMap,
    hasCodeViewer,
    openCode,
    resourceSourceInfo,
  } = S;

  // ---------- View: Metrics ----------
  const metricsState = { openHealthKeys: new Set() };

  function renderMetrics() {
    const main = S.main;
    if (!main) return;
    const cvEnabled = hasCodeViewer();
    const totalFiles = files.length || 1;
    const described = files.filter((f) => f.d && !f.auto).length;
    const totalLoc = files.reduce((s, f) => s + (f.loc || 0), 0);
    const pct = (n, d) => ((n / (d || 1)) * 100).toFixed(1);

    // findings, not files: an issue lists at most 40 files, `count` is all of them;
    // a dismissed issue is left out, as in the Health view
    const healthLeftOut = !G.health;
    const findingsOf = (it) => it.count || (it.items && it.items.length) || 1;
    const healthItems = (G.health?.issues || G.health?.items || []).filter((it) => !(SC.healthDismissed && SC.healthDismissed(it)));
    const issueCount = healthItems.reduce((s, it) => s + findingsOf(it), 0);

    // Complexity & coupling hotspots (prefer G.architect.hot, fallback to LOC + links)
    const linkDeg = new Map();
    for (const l of links) {
      if (l.a) linkDeg.set(l.a, (linkDeg.get(l.a) || 0) + 1);
      if (l.b) linkDeg.set(l.b, (linkDeg.get(l.b) || 0) + 1);
    }
    const hotspots = (G.architect?.hot && G.architect.hot.length)
      ? G.architect.hot.slice(0, 5)
      : files
          .filter((f) => f.kind === 'program')
          .map((f) => ({
            ref: 'f:' + f.p,
            label: f.name || f.p,
            loc: f.loc || 0,
            links: linkDeg.get('f:' + f.p) || 0,
            cc: null,
          }))
          .sort((a, b) => (b.loc + b.links * 20) - (a.loc + a.links * 20))
          .slice(0, 5);

    // Shared online & batch data (count shared before slicing to top 5)
    const allSharedData = (G.architect?.data && G.architect.data.length)
      ? G.architect.data.map((d) => ({
          ref: d.ref,
          label: d.label,
          both: !!d.both,
          users: (d.users || []).length,
          // a member that both reads and writes counts once
          summary: `${new Set([...(d.readers?.online || []), ...(d.writers?.online || [])]).size} online · ${new Set([...(d.readers?.batch || []), ...(d.writers?.batch || [])]).size} batch`,
        }))
      : datasets.map((d) => {
          const rN = (d.readers || []).length;
          const wN = (d.writers || []).length;
          return {
            ref: 'n:' + (nodes.find((n) => n.dataset === d.name)?.id || ''),
            label: d.name,
            both: false,
            users: rN + wN,
            summary: `${rN} ${rN === 1 ? 'reader' : 'readers'} · ${wN} ${wN === 1 ? 'writer' : 'writers'}`,
          };
        });
    // the list is capped (modes.py MAX_SHARED); the count is not
    const sharedBothCount = G.architect?.counts?.shared ?? allSharedData.filter((d) => d.both).length;
    const sharedData = allSharedData.slice(0, 5);

    const linkData = links.filter((l) => l.k === 'data' || l.k === 'import').length;
    const linkCall = links.filter((l) => l.k === 'call').length;
    const linkOther = Math.max(0, links.length - linkData - linkCall);

    // Resource breakdown derived from resourceItems() so counts match the Resources view
    const allRes = resourceItems();
    const extraCicsMq = nodes.filter((n) => (n.id?.startsWith('ext.cics.') && !n.dataset) || n.id?.startsWith('ext.mq.')).length;
    const resCounts = {
      VSAM: allRes.filter((x) => x.type === 'VSAM').length,
      DB2: allRes.filter((x) => x.type === 'DB2').length,
      IMS: allRes.filter((x) => x.type === 'IMS').length,
      CICS_MQ: allRes.filter((x) => x.type === 'CICS').length + extraCicsMq,
    };
    const actualRes = resCounts.VSAM + resCounts.DB2 + resCounts.IMS + resCounts.CICS_MQ;
    const totalRes = Math.max(1, actualRes);

    // 1. Blast Radius: most-shared copybooks & datasets (do not fall back to arbitrary program for IBM copybooks)
    const blastItems = [];
    const copybookRefs = new Map();
    for (const [, c] of Object.entries(codeMap)) {
      for (const cp of c.copies || []) {
        const name = cp[0];
        const target = cp[2] || '';
        if (!copybookRefs.has(name)) {
          copybookRefs.set(name, { name, ref: target ? 'f:' + target : '', kind: target ? 'Copybook' : 'System Copybook', count: 0 });
        }
        const entry = copybookRefs.get(name);
        if (!entry.ref && target) { entry.ref = 'f:' + target; entry.kind = 'Copybook'; }
        entry.count += 1;
      }
    }
    for (const d of datasets) {
      const users = new Set([...(d.readers || []), ...(d.writers || [])]);
      const nodeId = nodes.find((n) => n.dataset === d.name)?.id || '';
      blastItems.push({ name: d.name, ref: nodeId ? 'n:' + nodeId : '', kind: 'Dataset', count: users.size });
    }
    for (const c of copybookRefs.values()) blastItems.push(c);
    blastItems.sort((a, b) => b.count - a.count);

    // 2. Orphan / Unreferenced Members (0 incoming links and not an entry point)
    const incoming = new Set(links.map((l) => l.b).filter(Boolean));
    const entryFiles = new Set([
      ...routes.map((r) => 'f:' + r.f),
      ...uniqueFlows.map((fl) => fl.steps?.[0]?.ref).filter(Boolean),
    ]);
    const orphans = files
      .filter((f) => (f.kind === 'program' || f.kind === 'copybook') && !incoming.has('f:' + f.p) && !entryFiles.has('f:' + f.p))
      .sort((a, b) => (b.loc || 0) - (a.loc || 0));

    // 3. IBM & Vendor Utilities (n:ext.system)
    const utilCounts = new Map();
    for (const l of links) {
      if (l.b === 'n:ext.system' && Array.isArray(l.names)) {
        for (const u of l.names) utilCounts.set(u, (utilCounts.get(u) || 0) + 1);
      }
    }
    const utilities = [...utilCounts.entries()].sort((a, b) => b[1] - a[1]);

    // 4. Extracted Business Rules (G.rules)
    const rulesObj = G.rules || {};
    const ruleRows = Object.entries(rulesObj)
      .map(([path, val]) => {
        const list = Array.isArray(val) ? val : (val?.rules || []);
        return { path, name: path.split('/').pop().replace(/\.[^.]+$/, ''), count: list.length };
      })
      .filter((r) => r.count > 0)
      .sort((a, b) => b.count - a.count);
    const totalRules = ruleRows.reduce((s, r) => s + r.count, 0);

    // 5. Online / IMS Transaction vs Batch Footprint (deduplicated jobs, consistent denominator)
    // the same rule as the Transaction view: a TRAN route is CICS, and an IMS
    // screen counts unless an IMS route already lists its program
    const imsRoutes = routes.filter((r) => r.m !== 'TRAN' && ((r.m || '').toUpperCase().includes('IMS')
      || screens.some((s) => s.file === r.f && (s.tags || []).includes('IMS'))));
    const imsRouteFiles = new Set(imsRoutes.map((r) => r.f).filter(Boolean));
    const imsTxCount = imsRoutes.length
      + screens.filter((s) => (s.tags || []).includes('IMS') && s.file && !imsRouteFiles.has(s.file)).length;
    const cicsTxCount = Math.max(0, routes.length - imsRoutes.length);
    const dedupBatch = getDeduplicatedBatchFlows();
    const batchJobCount = dedupBatch.filter((f) => !f.id.startsWith('chain.')).length;
    const onlineProgs = new Set(routes.map((r) => 'f:' + r.f));
    for (const s of screens) if (s.file) onlineProgs.add('f:' + s.file);
    const batchProgs = new Set();
    for (const fl of dedupBatch) {
      for (const st of fl.steps || []) if (st.ref?.startsWith('f:')) batchProgs.add(st.ref);
    }
    const totalWorkloads = Math.max(1, imsTxCount + cicsTxCount + batchJobCount);

    // 6. Production Runtime Reality (present ONLY when runtime stats were imported)
    const rtRoot = (S.G || G || {}).runtime;
    const hasRuntime = Boolean(rtRoot && rtRoot.hasStats);
    const fmtRuns = (n) => {
      const v = Number(n);
      if (!Number.isFinite(v) || v < 0) return '0';
      if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(1).replace(/\.0$/, '')}M`;
      if (v >= 1_000) return `${(v / 1_000).toFixed(1).replace(/\.0$/, '')}K`;
      return v.toLocaleString();
    };
    const runtimeSectionHtml = hasRuntime ? (() => {
      const fileByUpper = new Map();
      for (const f of files) {
        if (!f || !f.p) continue;
        if (f.name) fileByUpper.set(String(f.name).toUpperCase(), f);
        const stem = String(f.p).split('/').pop().replace(/\.[^.]+$/, '').toUpperCase();
        if (stem && !fileByUpper.has(stem)) fileByUpper.set(stem, f);
      }
      const byName = rtRoot.byName || {};
      const entries = Object.entries(byName).map(([name, info]) => {
        const up = String(name).toUpperCase();
        const mf = fileByUpper.get(up) || null;
        return {
          name: up,
          path: mf?.p || '',
          ref: mf?.p ? 'f:' + mf.p : '',
          executions: Number(info?.executions) || 0,
          avgMs: typeof info?.avgMs === 'number' ? info.avgMs : null,
          tier: info?.dead ? 'dead' : String(info?.tier || 'warm').toLowerCase(),
          dead: Boolean(info?.dead || String(info?.tier || '').toLowerCase() === 'dead'),
        };
      });
      for (const f of files) {
        if (!f?.runtime) continue;
        const up = String(f.name || f.p.split('/').pop().replace(/\.[^.]+$/, '')).toUpperCase();
        if (entries.some((e) => e.name === up)) continue;
        entries.push({
          name: up,
          path: f.p,
          ref: 'f:' + f.p,
          executions: Number(f.runtime.executions) || 0,
          avgMs: typeof f.runtime.avgMs === 'number' ? f.runtime.avgMs : null,
          tier: f.runtime.dead ? 'dead' : String(f.runtime.tier || 'warm').toLowerCase(),
          dead: Boolean(f.runtime.dead || String(f.runtime.tier || '').toLowerCase() === 'dead'),
        });
      }
      const topTraffic = entries
        .filter((e) => !e.dead && e.executions > 0)
        .sort((a, b) => b.executions - a.executions)
        .slice(0, 5);
      const deadList = entries
        .filter((e) => e.dead)
        .sort((a, b) => a.name.localeCompare(b.name))
        .slice(0, 5);
      const sources = Array.isArray(rtRoot.sources) && rtRoot.sources.length
        ? rtRoot.sources.join(', ')
        : 'Imported telemetry';
      const periodLabel = typeof rtRoot.periodDays === 'number' && rtRoot.periodDays > 0
        ? `${rtRoot.periodDays}-day window`
        : 'Snapshot';
      const totalExecs = Number(rtRoot.totalExecutions) || entries.reduce((s, e) => s + e.executions, 0);
      const hotCount = Number.isFinite(Number(rtRoot.hotProgramCount))
        ? Number(rtRoot.hotProgramCount)
        : entries.filter((e) => e.tier === 'hot').length;
      const deadCount = Number.isFinite(Number(rtRoot.deadProgramCount))
        ? Number(rtRoot.deadProgramCount)
        : entries.filter((e) => e.dead).length;
      const totalItems = Number(rtRoot.totalRecords) || 0;
      const itemsLabel = totalItems
        ? ` · ${totalItems.toLocaleString()} ${totalItems === 1 ? 'item' : 'items'}`
        : '';

      return `
        <section class="zl-runtime-section" id="zl-runtime-reality" aria-label="Production Activity">
          <div class="zl-runtime-hdr">
            <div>
              <h2>Production Activity</h2>
              <p>${h(periodLabel)} · ${h(sources)}${itemsLabel}</p>
            </div>
          </div>
          <div class="zl-runtime-kpis">
            <div class="zl-runtime-kpi">
              <span class="zl-runtime-kpi-lbl">Total Runs</span>
              <strong class="zl-mono zl-runtime-kpi-val">${h(fmtRuns(totalExecs))}</strong>
            </div>
            <div class="zl-runtime-kpi">
              <span class="zl-runtime-kpi-lbl">High Traffic</span>
              <strong class="zl-mono zl-runtime-kpi-val is-hot">${hotCount.toLocaleString()}</strong>
            </div>
            <div class="zl-runtime-kpi">
              <span class="zl-runtime-kpi-lbl">Unused</span>
              <strong class="zl-mono zl-runtime-kpi-val is-dead">${deadCount.toLocaleString()}</strong>
            </div>
            <div class="zl-runtime-kpi">
              <span class="zl-runtime-kpi-lbl">Window</span>
              <strong class="zl-mono zl-runtime-kpi-val is-meta" title="${hk(`${periodLabel} · ${sources}`)}">${h(periodLabel)}</strong>
            </div>
          </div>
          <div class="zl-runtime-lists">
            <div class="zl-metric-card zl-runtime-list-card">
              <div class="zl-metric-hdr">
                <div>
                  <h2>Busiest Programs</h2>
                  <p>Highest production run volume</p>
                </div>
                <span class="zl-mono" style="font-size:12px;color:var(--frappe-red)">Top ${topTraffic.length}</span>
              </div>
              <div class="zl-prog-list">
                ${topTraffic.map((e) => {
                  const codeBtn = cvEnabled && e.path
                    ? `<button type="button" class="zl-inline-code-btn" data-metric-code="${hk(e.path)}" data-metric-label="${hk(e.name)}" data-metric-ctx="${hk(`Activity · ${e.name} (${fmtRuns(e.executions)} runs)`)}" title="View source of ${hk(e.path)}" aria-label="View source of ${hk(e.name)}">${ICONS.code}</button>`
                    : '';
                  const hotPill = e.tier === 'hot'
                    ? ' <span class="zl-badge zl-rt-badge zl-rt-hot" data-rt-tier="hot">Hot</span>'
                    : '';
                  return `
                    <div class="zl-prog-row-top ${e.ref ? 'zl-metric-link' : ''}" ${e.ref ? `tabindex="0" role="button" data-ref="${hk(e.ref)}" title="Click to open ${hk(e.name)} on the map" style="cursor:pointer;gap:8px;"` : 'style="cursor:default;gap:8px;"'}>
                      <span class="zl-mono zl-trunc" style="color:var(--frappe-text)">${h(e.name)}${hotPill}</span>
                      <span class="zl-mono" style="color:var(--frappe-subtext0);flex-shrink:0;display:inline-flex;align-items:center;gap:6px;"><span>${h(fmtRuns(e.executions))} runs${e.avgMs !== null ? ` · ${e.avgMs.toFixed(1)} ms` : ''}</span>${codeBtn}${e.ref ? '<span class="zl-hover-hint">→</span>' : ''}</span>
                    </div>
                  `;
                }).join('') || '<p style="font-size:13px;color:var(--frappe-subtext0);margin:0;">No production runs recorded.</p>'}
              </div>
            </div>
            <div class="zl-metric-card zl-runtime-list-card">
              <div class="zl-metric-hdr">
                <div>
                  <h2>Unused in Production</h2>
                  <p>Zero observed runs — safe candidates to retire</p>
                </div>
                <span class="zl-mono" style="font-size:12px;color:var(--frappe-yellow)">${deadCount} total</span>
              </div>
              <div class="zl-prog-list">
                ${deadList.map((e) => {
                  const codeBtn = cvEnabled && e.path
                    ? `<button type="button" class="zl-inline-code-btn" data-metric-code="${hk(e.path)}" data-metric-label="${hk(e.name)}" data-metric-ctx="${hk(`Unused · ${e.name}`)}" title="View source of ${hk(e.path)}" aria-label="View source of ${hk(e.name)}">${ICONS.code}</button>`
                    : '';
                  return `
                    <div class="zl-prog-row-top ${e.ref ? 'zl-metric-link' : ''}" ${e.ref ? `tabindex="0" role="button" data-ref="${hk(e.ref)}" title="Click to open ${hk(e.name)} on the map" style="cursor:pointer;gap:8px;"` : 'style="cursor:default;gap:8px;"'}>
                      <span class="zl-mono zl-trunc" style="color:var(--frappe-text)">${h(e.name)}</span>
                      <span class="zl-mono" style="flex-shrink:0;display:inline-flex;align-items:center;gap:6px;"><span class="zl-badge zl-rt-badge zl-rt-dead" data-rt-tier="dead" title="0 production runs observed">Unused</span>${codeBtn}${e.ref ? '<span class="zl-hover-hint">→</span>' : ''}</span>
                    </div>
                  `;
                }).join('') || '<p style="font-size:13px;color:var(--frappe-subtext0);margin:0;">All tracked programs executed in production.</p>'}
              </div>
            </div>
          </div>
        </section>
      `;
    })() : '';

    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Metrics</h1>
            <p>Coverage, hotspots, resources &amp; unresolved dependencies across ${h(projectName)}</p>
          </div>
        </header>
        ${runtimeSectionHtml}
        <div class="zl-metrics-grid">
          <section class="zl-metric-card">
            <div class="zl-metric-hdr">
              <div>
                <h2>Scan Coverage &amp; Composition</h2>
                <p>${files.length} members · ${totalLoc.toLocaleString()} LOC · ${links.length} edges</p>
              </div>
              <span class="zl-mono" style="font-size:12px;color:var(--frappe-lavender)">${pct(described, totalFiles)}% described</span>
            </div>
            <div class="zl-prog-list">
              <div>
                <div class="zl-prog-row-top">
                  <span>Described Members</span>
                  <span class="zl-mono" style="color:var(--frappe-lavender)">${described} / ${files.length} <span style="color:var(--frappe-subtext0)">(${pct(described, totalFiles)}%)</span></span>
                </div>
                <div class="zl-bar-track"><div class="zl-bar-fill" style="width:${pct(described, totalFiles)}%;background:var(--frappe-lavender)"></div></div>
              </div>
              <div>
                <div class="zl-prog-row-top">
                  <span>Data &amp; Copybook Edges</span>
                  <span class="zl-mono" style="color:var(--frappe-blue)">${linkData} <span style="color:var(--frappe-subtext0)">(${pct(linkData, links.length)}%)</span></span>
                </div>
                <div class="zl-bar-track"><div class="zl-bar-fill" style="width:${pct(linkData, links.length)}%;background:var(--frappe-blue)"></div></div>
              </div>
              <div>
                <div class="zl-prog-row-top">
                  <span>Program Call Edges</span>
                  <span class="zl-mono" style="color:var(--frappe-green)">${linkCall} <span style="color:var(--frappe-subtext0)">(${pct(linkCall, links.length)}%)</span></span>
                </div>
                <div class="zl-bar-track"><div class="zl-bar-fill" style="width:${pct(linkCall, links.length)}%;background:var(--frappe-green)"></div></div>
              </div>
              ${linkOther ? `<div>
                <div class="zl-prog-row-top">
                  <span>Other Edges (routes, screens)</span>
                  <span class="zl-mono" style="color:var(--frappe-subtext0)">${linkOther} <span style="color:var(--frappe-subtext0)">(${pct(linkOther, links.length)}%)</span></span>
                </div>
                <div class="zl-bar-track"><div class="zl-bar-fill" style="width:${pct(linkOther, links.length)}%;background:var(--frappe-overlay1, var(--frappe-subtext0))"></div></div>
              </div>` : ''}
            </div>
          </section>

          <section class="zl-metric-card">
            <div class="zl-metric-hdr">
              <div>
                <h2>Health Findings</h2>
                <p>${healthLeftOut ? 'The health check was left out of this copy of the map' : `${issueCount} total findings across ${healthItems.length} categories`}</p>
              </div>
              <span class="zl-mono" style="font-size:12px;color:${healthLeftOut || healthItems.length ? 'var(--frappe-subtext0)' : 'var(--frappe-green)'}">${healthLeftOut ? 'Not included' : healthItems.length ? 'Click row to expand' : 'Clean'}</span>
            </div>
            <div class="zl-prog-list zl-health-list">
              ${healthItems.map((it, idx) => {
                const n = findingsOf(it);
                const sevColor = it.severity === 'high' ? 'var(--frappe-red)' : it.severity === 'medium' ? 'var(--frappe-peach)' : 'var(--frappe-yellow)';
                const notes = it.notes || {};
                const locsByRef = new Map();
                for (const loc of it.locations || []) {
                  const key = 'f:' + loc.file;
                  if (!locsByRef.has(key)) locsByRef.set(key, []);
                  if (loc.line != null && !locsByRef.get(key).includes(loc.line)) locsByRef.get(key).push(loc.line);
                }
                const refs = it.items || [];
                const rawTitle = it.title || it.kind || 'Finding';
                const cleanTitle = String(rawTitle).replace(/\s*\(\d+\s+findings?(?:\(s\))?\)\s*$/i, '').trim() || rawTitle;
                const issueKey = String(it.id || it.kind || cleanTitle || idx);
                const isOpen = metricsState.openHealthKeys.has(issueKey);
                return `
                  <div class="zl-issue-item" style="border-bottom:1px solid var(--hair);padding-bottom:8px;">
                    <div class="zl-prog-row-top zl-issue-toggle" tabindex="0" role="button" aria-expanded="${isOpen ? 'true' : 'false'}" aria-controls="zl-issue-detail-${idx}" data-idx="${idx}" data-issue-key="${hk(issueKey)}" style="cursor:pointer;gap:8px;margin-bottom:0;">
                      <span class="zl-trunc" style="color:var(--frappe-text)" title="${hk(cleanTitle)}">${h(cleanTitle)}</span>
                      <span class="zl-mono" style="color:${sevColor};flex-shrink:0;">${n} <span class="zl-issue-chev">${isOpen ? '▴' : '▾'}</span></span>
                    </div>
                    <div class="zl-issue-detail" id="zl-issue-detail-${idx}" ${isOpen ? '' : 'hidden'} style="margin-top:8px;padding:10px;border-radius:6px;background:var(--frappe-base);font-size:12px;">
                      ${it.detail ? `<p style="margin:0 0 8px;color:var(--frappe-subtext1);line-height:1.45;">${h(it.detail)}</p>` : ''}
                      ${refs.map((ref) => {
                        const file = ref.replace(/^f:/, '');
                        const lines = locsByRef.get(ref) || [];
                        const lineSuffix = lines.length ? ':' + lines.join(', ') : '';
                        const missing = notes[ref] || '';
                        const isFile = ref.startsWith('f:');
                        const codeBtn = cvEnabled && isFile
                          ? `<button type="button" class="zl-inline-code-btn" data-metric-code="${hk(file)}" data-metric-lines="${hk(lines.join(','))}" data-metric-ctx="${hk(`Health · ${cleanTitle}`)}" title="View ${hk(file)}${hk(lineSuffix)} in source" aria-label="View source of ${hk(file)}">${ICONS.code}</button>`
                          : '';
                        return `<div class="zl-metric-link" tabindex="0" role="button" data-ref="${hk(ref)}" title="Click to open ${hk(file)} on the map" style="display:flex;flex-direction:column;gap:2px;padding:5px 6px;border-radius:4px;cursor:pointer;font-family:var(--mono);font-size:11.5px;">
                          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;min-width:0;">
                            <span class="zl-trunc" style="color:var(--frappe-lavender);min-width:0;">${h(file)}${h(lineSuffix)}</span>
                            <span style="display:inline-flex;align-items:center;gap:4px;flex-shrink:0;">${codeBtn}<span style="color:var(--frappe-subtext0);">→</span></span>
                          </div>
                          ${missing ? `<div style="color:var(--frappe-peach);white-space:normal;overflow-wrap:anywhere;line-height:1.4;">${h(missing)}</div>` : ''}
                        </div>`;
                      }).join('')}
                    </div>
                  </div>
                `;
              }).join('') || `<p style="font-size:13px;color:var(--frappe-subtext0);margin:0;">${healthLeftOut ? 'Export the map with the health check ticked to see its findings here.' : 'Nothing the health check looks for was found.'}</p>`}
            </div>
          </section>

          <section class="zl-metric-card">
            <div class="zl-metric-hdr">
              <div>
                <h2>Resource Breakdown</h2>
                <p>${actualRes} total data stores across ${h(projectName)}</p>
              </div>
              <span class="zl-mono" style="font-size:12px;color:var(--frappe-blue)">${actualRes} resources</span>
            </div>
            <div class="zl-prog-list">
              ${[
                ['Datasets / VSAM', resCounts.VSAM, 'var(--frappe-lavender)'],
                ['DB2 Tables', resCounts.DB2, 'var(--frappe-blue)'],
                ['IMS Databases', resCounts.IMS, 'var(--frappe-green)'],
                ['CICS Files & MQ', resCounts.CICS_MQ, 'var(--frappe-yellow)'],
              ].map(([label, n, color]) => `
                <div>
                  <div class="zl-prog-row-top">
                    <span>${label}</span>
                    <span class="zl-mono" style="color:${color}">${n} <span style="color:var(--frappe-subtext0)">(${pct(n, totalRes)}%)</span></span>
                  </div>
                  <div class="zl-bar-track"><div class="zl-bar-fill" style="width:${pct(n, totalRes)}%;background:${color}"></div></div>
                </div>
              `).join('')}
            </div>
          </section>

          <section class="zl-metric-card">
            <div class="zl-metric-hdr">
              <div>
                <h2>Complexity &amp; Coupling Hotspots</h2>
                <p>Largest or most-connected programs</p>
              </div>
              <span class="zl-mono" style="font-size:12px;color:var(--frappe-lavender)">Top ${hotspots.length}</span>
            </div>
            <div class="zl-prog-list">
              ${hotspots.map((hp) => {
                const hpFile = String(hp.ref || '').startsWith('f:') ? String(hp.ref).slice(2) : '';
                const codeBtn = cvEnabled && hpFile
                  ? `<button type="button" class="zl-inline-code-btn" data-metric-code="${hk(hpFile)}" data-metric-label="${hk(hp.label)}" data-metric-ctx="${hk(`Hotspot · ${hp.label}${hp.cc ? ' · CC ' + hp.cc : ''}`)}" title="View source of ${hk(hp.label)}" aria-label="View source of ${hk(hp.label)}">${ICONS.code}</button>`
                  : '';
                return `
                <div class="zl-prog-row-top zl-metric-link" tabindex="0" role="button" data-ref="${hk(hp.ref)}" title="Click to open ${hk(hp.label)} on the map" style="cursor:pointer;gap:8px;">
                  <span class="zl-mono" style="color:var(--frappe-text)">${h(hp.label)}</span>
                  <span class="zl-mono" style="color:var(--frappe-subtext0);flex-shrink:0;display:inline-flex;align-items:center;gap:6px;">
                    <span>${hp.loc} LOC${hp.cc ? ` · CC ${hp.cc}` : ''} · ${hp.links} links</span>${codeBtn}<span class="zl-hover-hint">→</span>
                  </span>
                </div>
              `;
              }).join('') || '<p style="font-size:13px;color:var(--frappe-subtext0);margin:0;">No program hotspots recorded.</p>'}
            </div>
          </section>

          <section class="zl-metric-card">
            <div class="zl-metric-hdr">
              <div>
                <h2>Shared Online &amp; Batch Data</h2>
                <p>${datasets.length} datasets · ${routes.length} txns · ${dedupBatch.length} batch flows</p>
              </div>
              <span class="zl-mono" style="font-size:12px;color:var(--frappe-blue)">${sharedBothCount} shared</span>
            </div>
            <div class="zl-prog-list">
              ${(() => {
                const resById = new Map();
                const resByName = new Map();
                if (cvEnabled) {
                  for (const r of allRes) {
                    const src = resourceSourceInfo(r);
                    if (!src?.path) continue;
                    if (r.id && !resById.has(r.id)) resById.set(r.id, src);
                    const nm = String(r.name || '').toUpperCase();
                    if (nm && !resByName.has(nm)) resByName.set(nm, src);
                  }
                }
                const findResSrc = (ref, label) => (ref && resById.get(ref)) || resByName.get(String(label || '').toUpperCase()) || null;
                return sharedData.map((d) => {
                  const src = cvEnabled ? findResSrc(d.ref, d.label) : null;
                  const codeBtn = cvEnabled && src?.path
                    ? `<button type="button" class="zl-inline-code-btn" data-metric-code="${hk(src.path)}" data-metric-lines="${hk(String(src.line || 1))}" data-metric-label="${hk(src.label || d.label)}" data-metric-ctx="${hk(`Shared Data · ${d.label}`)}" title="View source of ${hk(src.path)}" aria-label="View source of ${hk(d.label)}">${ICONS.code}</button>`
                    : '';
                  return `
                <div class="zl-prog-row-top zl-metric-link" ${d.ref ? `tabindex="0" role="button" data-ref="${hk(d.ref)}" title="Click to open ${hk(d.label)} on the map" style="cursor:pointer;gap:8px;"` : 'style="cursor:default;gap:8px;"'}>
                  <span class="zl-mono zl-trunc" style="color:var(--frappe-text)">${h(d.label)}</span>
                  <span class="zl-mono" style="color:${d.both ? 'var(--frappe-peach)' : 'var(--frappe-blue)'};flex-shrink:0;display:inline-flex;align-items:center;gap:6px;"><span>${h(d.summary)}</span>${codeBtn}${d.ref ? '<span class="zl-hover-hint">→</span>' : ''}</span>
                </div>
              `;
                }).join('') || '<p style="font-size:13px;color:var(--frappe-subtext0);margin:0;">No shared datasets or tables found.</p>';
              })()}
            </div>
          </section>

          <section class="zl-metric-card">
            <div class="zl-metric-hdr">
              <div>
                <h2>Blast Radius (Shared Layouts &amp; Data)</h2>
                <p>Copybooks &amp; datasets with the most dependents</p>
              </div>
              <span class="zl-mono" style="font-size:12px;color:var(--frappe-lavender)">Top ${Math.min(5, blastItems.length)}</span>
            </div>
            <div class="zl-prog-list">
              ${blastItems.slice(0, 5).map((b) => {
                let bFile = cvEnabled && String(b.ref || '').startsWith('f:') ? String(b.ref).slice(2) : '';
                let bLine = 1;
                if (cvEnabled && !bFile && b.kind === 'Dataset') {
                  const dsMatch = allRes.find((r) => r.dataset && String(r.name || '').toUpperCase() === String(b.name || '').toUpperCase());
                  const src = resourceSourceInfo(dsMatch);
                  if (src?.path) { bFile = src.path; bLine = src.line || 1; }
                }
                const codeBtn = cvEnabled && bFile
                  ? `<button type="button" class="zl-inline-code-btn" data-metric-code="${hk(bFile)}" data-metric-lines="${hk(String(bLine))}" data-metric-label="${hk(b.name)}" data-metric-ctx="${hk(`Blast Radius · ${b.name} (${b.count} refs)`)}" title="View source of ${hk(b.name)}" aria-label="View source of ${hk(b.name)}">${ICONS.code}</button>`
                  : '';
                return `
                <div class="zl-prog-row-top ${b.ref ? 'zl-metric-link' : ''}" ${b.ref ? `tabindex="0" role="button" data-ref="${hk(b.ref)}" title="Click to open ${hk(b.name)} on the map" style="cursor:pointer;gap:8px;"` : `title="${hk(b.name)} (external / IBM-supplied)" style="cursor:default;gap:8px;padding:4px 6px;"`}>
                  <span class="zl-mono zl-trunc" style="color:var(--frappe-text)">${h(b.name)}</span>
                  <span class="zl-mono" style="color:var(--frappe-blue);flex-shrink:0;display:inline-flex;align-items:center;gap:6px;"><span>${h(b.kind)} · ${b.count} refs</span>${codeBtn}${b.ref ? '<span class="zl-hover-hint">→</span>' : ''}</span>
                </div>
              `;
              }).join('') || '<p style="font-size:13px;color:var(--frappe-subtext0);margin:0;">No shared copybooks or datasets found.</p>'}
            </div>
          </section>

          <section class="zl-metric-card">
            <div class="zl-metric-hdr">
              <div>
                <h2>Orphan / Unreferenced Members</h2>
                <p>${orphans.length} members with 0 incoming calls or copies</p>
              </div>
              <span class="zl-mono" style="font-size:12px;color:${orphans.length ? 'var(--frappe-yellow)' : 'var(--frappe-green)'}">${orphans.length ? orphans.length + ' found' : 'None'}</span>
            </div>
            <div class="zl-prog-list">
              ${orphans.slice(0, 5).map((f) => `
                <div class="zl-prog-row-top zl-metric-link" tabindex="0" role="button" data-ref="${hk('f:' + f.p)}" title="Click to open ${hk(f.name || f.p)} on the map" style="cursor:pointer;gap:8px;">
                  <span class="zl-mono zl-trunc" style="color:var(--frappe-text)">${h(f.name || f.p)}</span>
                  <span class="zl-mono" style="color:var(--frappe-yellow);flex-shrink:0;display:inline-flex;align-items:center;gap:6px;"><span>${h((f.l || f.kind || '').toUpperCase())} · ${f.loc || 0} LOC</span>${cvEnabled ? `<button type="button" class="zl-inline-code-btn" data-metric-code="${hk(f.p)}" data-metric-label="${hk(f.name || f.p)}" data-metric-ctx="${hk(`Orphan · ${f.name || f.p}`)}" title="View source of ${hk(f.p)}" aria-label="View source of ${hk(f.name || f.p)}">${ICONS.code}</button>` : ''}<span class="zl-hover-hint">→</span></span>
                </div>
              `).join('') || '<p style="font-size:13px;color:var(--frappe-subtext0);margin:0;">Every program and copybook is referenced.</p>'}
            </div>
          </section>

          <section class="zl-metric-card">
            <div class="zl-metric-hdr">
              <div>
                <h2>IBM &amp; Vendor Utilities</h2>
                <p>${utilities.length} distinct system utilities invoked</p>
              </div>
              <span class="zl-mono" style="font-size:12px;color:var(--frappe-peach)">${utilities.reduce((s, [, c]) => s + c, 0)} calls</span>
            </div>
            <div class="zl-prog-list">
              ${utilities.slice(0, 5).map(([name, count]) => `
                <div class="zl-prog-row-top zl-metric-link" tabindex="0" role="button" data-ref="n:ext.system" title="Click to open System Utilities on the map" style="cursor:pointer;gap:8px;">
                  <span class="zl-mono" style="color:var(--frappe-text)">${h(name)}</span>
                  <span class="zl-mono" style="color:var(--frappe-peach);flex-shrink:0;">${count} ${count === 1 ? 'member' : 'members'}<span class="zl-hover-hint">→</span></span>
                </div>
              `).join('') || '<p style="font-size:13px;color:var(--frappe-subtext0);margin:0;">No IBM or vendor utilities detected.</p>'}
            </div>
          </section>

          <section class="zl-metric-card">
            <div class="zl-metric-hdr">
              <div>
                <h2>Extracted Business Rules</h2>
                <p>${totalRules} rules extracted across ${ruleRows.length} programs</p>
              </div>
              <span class="zl-mono" style="font-size:12px;color:var(--frappe-green)">${totalRules} rules</span>
            </div>
            <div class="zl-prog-list">
              ${ruleRows.slice(0, 5).map((r) => `
                <div class="zl-prog-row-top zl-metric-link" tabindex="0" role="button" data-ref="${hk('f:' + r.path)}" title="Click to open ${hk(r.name)} on the map" style="cursor:pointer;gap:8px;">
                  <span class="zl-mono zl-trunc" style="color:var(--frappe-text)">${h(r.name)}</span>
                  <span class="zl-mono" style="color:var(--frappe-green);flex-shrink:0;display:inline-flex;align-items:center;gap:6px;"><span>${r.count} ${r.count === 1 ? 'rule' : 'rules'}</span>${cvEnabled ? `<button type="button" class="zl-inline-code-btn" data-metric-code="${hk(r.path)}" data-metric-label="${hk(r.name)}" data-metric-ctx="${hk(`Business Rules · ${r.name} (${r.count})`)}" title="View source of ${hk(r.path)}" aria-label="View source of ${hk(r.name)}">${ICONS.code}</button>` : ''}<span class="zl-hover-hint">→</span></span>
                </div>
              `).join('') || '<p style="font-size:13px;color:var(--frappe-subtext0);margin:0;">No business rules extracted in this scan.</p>'}
            </div>
          </section>
          <section class="zl-metric-card">
            <div class="zl-metric-hdr">
              <div>
                <h2>IMS / Online vs. Batch Footprint</h2>
                <p>${cicsTxCount} CICS · ${imsTxCount} IMS txns vs. ${batchJobCount} batch jobs</p>
              </div>
              <span class="zl-mono" style="font-size:12px;color:var(--frappe-blue)">${onlineProgs.size} online progs · ${batchProgs.size} batch progs</span>
            </div>
            <div class="zl-prog-list">
              <div>
                <div class="zl-prog-row-top">
                  <span>IMS Transactions</span>
                  <span class="zl-mono" style="color:var(--frappe-green)">${imsTxCount} <span style="color:var(--frappe-subtext0)">(${pct(imsTxCount, totalWorkloads)}%)</span></span>
                </div>
                <div class="zl-bar-track"><div class="zl-bar-fill" style="width:${pct(imsTxCount, totalWorkloads)}%;background:var(--frappe-green)"></div></div>
              </div>
              <div>
                <div class="zl-prog-row-top">
                  <span>CICS Online Transactions</span>
                  <span class="zl-mono" style="color:var(--frappe-lavender)">${cicsTxCount} <span style="color:var(--frappe-subtext0)">(${pct(cicsTxCount, totalWorkloads)}%)</span></span>
                </div>
                <div class="zl-bar-track"><div class="zl-bar-fill" style="width:${pct(cicsTxCount, totalWorkloads)}%;background:var(--frappe-lavender)"></div></div>
              </div>
              <div>
                <div class="zl-prog-row-top">
                  <span>Batch JCL Jobs (${batchProgs.size} members)</span>
                  <span class="zl-mono" style="color:var(--frappe-peach)">${batchJobCount} <span style="color:var(--frappe-subtext0)">(${pct(batchJobCount, totalWorkloads)}%)</span></span>
                </div>
                <div class="zl-bar-track"><div class="zl-bar-fill" style="width:${pct(batchJobCount, totalWorkloads)}%;background:var(--frappe-peach)"></div></div>
              </div>
            </div>
          </section>
        </div>
        <div class="zl-metric-foot">
          <span>10 scan-backed metrics · ${h(projectName)}</span>
          <span class="zl-mono">Lucille Floorplan Metrics</span>
        </div>
      </div>
    `;
    const toggleIssue = (el) => {
      const box = document.getElementById('zl-issue-detail-' + el.dataset.idx);
      if (!box) return;
      box.hidden = !box.hidden;
      const expanded = !box.hidden;
      el.setAttribute('aria-expanded', String(expanded));
      const chev = el.querySelector('.zl-issue-chev');
      if (chev) chev.textContent = expanded ? '▴' : '▾';
      const key = el.dataset.issueKey;
      if (key) {
        if (expanded) metricsState.openHealthKeys.add(key);
        else metricsState.openHealthKeys.delete(key);
      }
    };
    bindRowActivation(main, '.zl-issue-toggle', toggleIssue);
    main.querySelectorAll('[data-metric-code]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        const rawLines = String(btn.dataset.metricLines || '').split(',').map((n) => parseInt(n, 10)).filter((n) => Number.isFinite(n) && n > 0);
        const opts = {
          label: btn.dataset.metricLabel || '',
          context: btn.dataset.metricCtx || '',
          triggerEl: btn,
        };
        if (rawLines.length > 1) { opts.lines = rawLines; opts.line = rawLines[0]; }
        else if (rawLines.length === 1) opts.line = rawLines[0];
        openCode(btn.dataset.metricCode, opts);
      });
    });
    bindRowActivation(main, '.zl-metric-link[data-ref]', (el, ev) => {
      if (!el.dataset.ref) return;
      ev.stopPropagation();
      openInMap(el.dataset.ref);
    });
  }

  S.registerView('metrics', renderMetrics);
})();
