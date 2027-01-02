// lucille: Home view and inline Ask SSE lifecycle.
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;
  const {
    SC,
    G,
    h,
    hk,
    SERVER,
    projectName,
    ICONS,
    files,
    nodes,
    links,
    routes,
    datasets,
    screens,
    flowById,
    getDeduplicatedBatchFlows,
    resourceItems,
    openInMap,
    playInMap,
    hasCodeViewer,
    openCode,
  } = S;

  const AI_HINT_STORAGE_KEY = 'zl-hide-ai-hint:v1';

  function isAiHintDismissed() {
    try {
      return window.localStorage?.getItem(AI_HINT_STORAGE_KEY) === '1';
    } catch {
      return false;
    }
  }

  function dismissAiHint() {
    try {
      window.localStorage?.setItem(AI_HINT_STORAGE_KEY, '1');
    } catch {
      /* ignore storage quota / privacy mode */
    }
  }

  function ensureHomeUxStyles() {
    if (typeof document === 'undefined' || !document.head) return;
    if (document.getElementById('zl-home-ux-styles')) return;
    const style = document.createElement('style');
    style.id = 'zl-home-ux-styles';
    style.textContent = `
.zl-home-inner {
  max-width: 760px;
}
.zl-home-ask,
.zl-home-results,
.zl-home-answer {
  max-width: 640px;
}
.zl-ai-offline-wrap {
  margin-top: 14px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  width: 100%;
  max-width: 640px;
}
.zl-ai-offline-wrap[hidden] { display: none; }
.zl-ai-pill {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  border-radius: 999px;
  border: 1px solid var(--hair);
  background: transparent;
  padding: 2px 4px 2px 10px;
  font-family: var(--mono);
  font-size: 11.5px;
  color: var(--frappe-subtext0);
  transition: border-color 140ms ease, background-color 140ms ease;
}
.zl-ai-pill:hover {
  border-color: var(--hair-2);
  background: var(--frappe-mantle);
}
.zl-ai-pill-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
  padding: 3px 6px 3px 0;
}
.zl-ai-pill-btn:hover {
  color: var(--frappe-text);
}
.zl-ai-pill-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--frappe-peach, #ef9f76);
  flex-shrink: 0;
}
.zl-ai-pill-setup {
  color: var(--frappe-lavender);
  font-weight: 500;
}
.zl-ai-pill-dismiss {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--frappe-subtext0);
  font-size: 14px;
  line-height: 1;
  cursor: pointer;
  padding: 0;
  transition: background-color 140ms ease, color 140ms ease;
}
.zl-ai-pill-dismiss:hover {
  background: var(--frappe-surface0);
  color: var(--frappe-text);
}
.zl-ai-hint-pop {
  width: 100%;
  box-sizing: border-box;
  text-align: left;
  padding: 12px 14px;
  border-radius: 10px;
  border: 1px solid var(--hair-2);
  background: var(--frappe-mantle);
  color: var(--frappe-subtext1);
  font-size: 12.5px;
  line-height: 1.55;
}
.zl-ai-hint-pop[hidden] { display: none; }
.zl-home .zl-ai-hint-pop p {
  margin: 0 0 8px;
  font-size: 12.5px;
  color: var(--frappe-subtext1);
}
.zl-ai-hint-pop code {
  font-family: var(--mono);
  font-size: 11.5px;
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--frappe-surface0);
  color: var(--frappe-text);
}
.zl-ai-hint-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.zl-ai-hint-action {
  padding: 4px 10px;
  border-radius: 6px;
  border: 1px solid var(--hair-2);
  background: var(--frappe-surface0);
  color: var(--frappe-text);
  font-family: var(--mono);
  font-size: 11.5px;
  cursor: pointer;
  transition: border-color 140ms ease, color 140ms ease;
}
.zl-ai-hint-action:hover {
  border-color: var(--frappe-lavender);
  color: var(--frappe-lavender);
}
.zl-role-section {
  width: 100%;
  margin-top: 38px;
  text-align: left;
}
.zl-role-heading {
  font-family: var(--mono);
  font-size: 10.5px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.09em;
  color: var(--frappe-subtext0);
  opacity: 0.85;
  margin: 0 0 14px;
  text-align: center;
}
.zl-role-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 14px;
  width: 100%;
}
.zl-role-card {
  display: flex;
  flex-direction: column;
  justify-content: flex-start;
  gap: 6px;
  padding: 18px 20px;
  border-radius: 10px;
  border: 1px solid var(--hair);
  background: var(--frappe-mantle);
  color: var(--frappe-text);
  text-align: left;
  font-family: inherit;
  cursor: pointer;
  transition: border-color 150ms ease, background-color 150ms ease, transform 150ms ease;
}
.zl-role-card:hover {
  border-color: color-mix(in srgb, var(--frappe-lavender) 55%, var(--hair-2));
  background: var(--frappe-surface0);
  transform: translateY(-1px);
}
.zl-role-card:focus-visible {
  outline: 2px solid var(--frappe-lavender);
  outline-offset: 2px;
}
.zl-role-card-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
}
.zl-role-eyebrow {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-family: var(--mono);
  font-size: 11px;
  font-weight: 500;
  color: var(--frappe-lavender);
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.zl-role-card[data-role-kind="analyst"] .zl-role-eyebrow {
  color: var(--frappe-teal, #81c8be);
}
.zl-role-card[data-role-kind="developer"] .zl-role-eyebrow {
  color: var(--frappe-blue, #8caaee);
}
.zl-role-card[data-role-kind="architect"] .zl-role-eyebrow {
  color: var(--frappe-peach, #ef9f76);
}
.zl-role-arrow {
  font-family: var(--mono);
  font-size: 12px;
  color: var(--frappe-subtext0);
  flex-shrink: 0;
  opacity: 0.65;
  transition: transform 150ms ease, color 150ms ease, opacity 150ms ease;
}
.zl-role-card:hover .zl-role-arrow {
  color: var(--frappe-lavender);
  opacity: 1;
  transform: translateX(2px);
}
.zl-role-target {
  font-family: var(--mono);
  font-size: 14px;
  font-weight: 600;
  color: var(--frappe-text);
  margin-top: 2px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.zl-role-card .zl-role-desc {
  font-size: 12.5px;
  line-height: 1.45;
  color: var(--frappe-subtext0);
  margin: 0;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
@media (max-width: 780px) {
  .zl-role-grid { grid-template-columns: repeat(auto-fit, minmax(215px, 1fr)); }
}
:root[data-theme="light"] .zl-role-card[data-role-kind="analyst"] .zl-role-eyebrow {
  color: #0f766e;
}
:root[data-theme="light"] .zl-role-card[data-role-kind="developer"] .zl-role-eyebrow {
  color: #1d4ed8;
}
:root[data-theme="light"] .zl-role-card[data-role-kind="architect"] .zl-role-eyebrow {
  color: #b45309;
}
:root[data-theme="light"] .zl-ai-pill-dot {
  background: #c2410c;
}
@media (max-width: 640px) {
  .zl-role-grid { grid-template-columns: 1fr; }
}
@media (prefers-reduced-motion: reduce) {
  .zl-role-card,
  .zl-role-arrow,
  .zl-ai-pill,
  .zl-ai-pill-dismiss,
  .zl-ai-hint-action {
    transition-duration: 0.01ms !important;
  }
  .zl-role-card:hover,
  .zl-role-card:hover .zl-role-arrow {
    transform: none;
  }
}
`;
    document.head.appendChild(style);
  }

  function langOfFile(f) {
    const k = String(f?.l || f?.k || f?.lang || '').toUpperCase();
    if (f?.kind === 'copybook' || k === 'COPYBOOK' || /\.(cpy|copy)$/i.test(f?.p || '')) return 'COPYBOOK';
    if (k === 'BMS' || /\.bms$/i.test(f?.p || '')) return 'BMS';
    if (k === 'COBOL' || /\.(cbl|cob)$/i.test(f?.p || '')) return 'COBOL';
    if (k === 'ASM' || k === 'HLASM' || /\.(asm|s)$/i.test(f?.p || '')) return 'ASM';
    if (k === 'REXX' || /\.rexx?$/i.test(f?.p || '')) return 'REXX';
    if (k === 'PLI' || k === 'PL/I' || /\.(pli|pl1)$/i.test(f?.p || '')) return 'PL/I';
    if (k === 'JCL' || /\.(jcl|proc)$/i.test(f?.p || '')) return 'JCL';
    return k || 'OTHER';
  }

  function pickHotProgram() {
    if (!Array.isArray(files) || !files.length) return null;
    const fileByPath = new Map(files.filter((f) => f && f.p).map((f) => [f.p, f]));
    const hotList = Array.isArray(G?.architect?.hot) ? G.architect.hot : [];
    for (const hot of hotList) {
      const ref = String(hot?.ref || '');
      const p = ref.startsWith('f:') ? ref.slice(2) : ref;
      const f = fileByPath.get(p);
      if (f) {
        return {
          file: f,
          meta: hot.cc ? `CC ${hot.cc}` : (f.loc ? `${f.loc.toLocaleString()} LOC` : ''),
        };
      }
    }
    const degree = new Map();
    for (const l of links || []) {
      if (l.a && l.a.startsWith('f:')) degree.set(l.a.slice(2), (degree.get(l.a.slice(2)) || 0) + (l.w || 1));
      if (l.b && l.b.startsWith('f:')) degree.set(l.b.slice(2), (degree.get(l.b.slice(2)) || 0) + (l.w || 1));
    }
    const candidates = files.filter((f) => f && f.p);
    const nonCopy = candidates.filter((f) => langOfFile(f) !== 'COPYBOOK');
    const pool = nonCopy.length ? nonCopy : candidates;
    const sorted = pool.slice().sort((a, b) => {
      const degDiff = (degree.get(b.p) || 0) - (degree.get(a.p) || 0);
      if (degDiff !== 0) return degDiff;
      return (b.loc || 0) - (a.loc || 0);
    });
    const best = sorted[0];
    if (!best) return null;
    const deg = degree.get(best.p) || 0;
    return {
      file: best,
      meta: deg > 0 ? `${deg} ${deg === 1 ? 'connection' : 'connections'}` : (best.loc ? `${best.loc.toLocaleString()} LOC` : ''),
    };
  }

  function buildRoleQuickStartCards({ busiestDsId, busiestDsName, topBatch }) {
    const cards = [];
    const resList = typeof resourceItems === 'function' ? resourceItems() : [];

    // 1. Analyst · Trace data flow (Data Lineage or Resource Detail)
    // Resolve window.ZL_OPEN_LINEAGE lazily inside run() because 97-lineage/40-view.js
    // executes after 95-shell/90-router.js runs the initial renderHome() on cold boot.
    const linStores = Array.isArray(G?.lineage?.stores) ? G.lineage.stores : [];
    const linEdges = Array.isArray(G?.lineage?.edges) ? G.lineage.edges : [];
    if (linStores.length) {
      const edgeCounts = new Map();
      for (const e of linEdges) {
        if (e && e.s != null) edgeCounts.set(e.s, (edgeCounts.get(e.s) || 0) + 1);
        if (e && e.store != null) edgeCounts.set(e.store, (edgeCounts.get(e.store) || 0) + 1);
      }
      let bestStore = null;
      let bestScore = -1;
      linStores.forEach((st, idx) => {
        if (!st || !st.name) return;
        const nameMatch = busiestDsName && (st.name === busiestDsName || st.name.endsWith('.' + busiestDsName)) ? 1000 : 0;
        const score = nameMatch + (edgeCounts.get(idx) || 0) + (edgeCounts.get(st.name) || 0);
        if (score > bestScore) {
          bestScore = score;
          bestStore = st;
        }
      });
      if (bestStore) {
        cards.push({
          kind: 'analyst',
          eyebrow: 'Analyst · Data flow',
          target: bestStore.name,
          desc: 'Trace upstream writers, jobs, and downstream consumers.',
          run: () => {
            if (typeof window.ZL_OPEN_LINEAGE === 'function') {
              window.ZL_OPEN_LINEAGE(bestStore.name, bestStore.kind || 'dataset');
            } else {
              S.setView?.('lineage');
            }
          },
        });
      }
    } else if (resList.length) {
      const resTarget = resList.find((x) => (busiestDsId && x.id === busiestDsId) || (busiestDsName && (x.name === busiestDsName || x.name.endsWith('.' + busiestDsName)))) || resList[0];
      if (resTarget) {
        cards.push({
          kind: 'analyst',
          eyebrow: 'Analyst · Data flow',
          target: resTarget.name,
          desc: 'Inspect record fields, schema, and programs using this store.',
          run: () => {
            S.setView?.('resources', { skipRender: true, skipPush: true });
            S.renderResourceDetail?.(resTarget);
          },
        });
      }
    }

    // 2. Developer · Inspect hot program (Program Detail)
    const hotPick = pickHotProgram();
    if (hotPick && hotPick.file) {
      const f = hotPick.file;
      const lang = langOfFile(f);
      const progObj = {
        path: f.p,
        name: f.name || f.p.split('/').pop(),
        lang,
        desc: f.d || `${S.formatLangLabel ? S.formatLangLabel(lang) : lang} member`,
        loc: f.loc || 0,
      };
      cards.push({
        kind: 'developer',
        eyebrow: 'Developer · Hot program',
        target: progObj.name,
        desc: f.d || 'Review calls, copybooks, data access, and source.',
        run: () => {
          S.setView?.('programs', { skipRender: true, skipPush: true });
          S.renderProgramDetail?.(progObj, S.views?.programs);
        },
      });
    }

    // 3. Architect · Check change impact (or Batch flow / 3270 Screen fallback)
    // Resolve window.ZL_OPEN_IMPACT lazily inside run() because 96-crud-impact/50-impact-view.js
    // executes after 95-shell/90-router.js runs the initial renderHome() on cold boot.
    const crudStores = Array.isArray(G?.crud?.stores) ? G.crud.stores : [];
    const crudMembers = Array.isArray(G?.crud?.members) ? G.crud.members : [];
    if (crudStores.length || crudMembers.length) {
      let impactTarget = null;
      let targetLabel = '';
      if (crudStores.length) {
        let bestIdx = 0;
        let bestScore = -1;
        crudStores.forEach((st, idx) => {
          const hit = busiestDsName && st?.name && (st.name === busiestDsName || st.name.endsWith('.' + busiestDsName)) ? 1000 : 0;
          if (hit > bestScore) {
            bestScore = hit;
            bestIdx = idx;
          }
        });
        impactTarget = bestIdx;
        targetLabel = crudStores[bestIdx]?.name || 'Shared store';
      } else {
        const mem = (hotPick?.file && crudMembers.find((m) => m.ref === 'f:' + hotPick.file.p)) || crudMembers[0];
        if (mem?.ref) {
          impactTarget = mem.ref;
          targetLabel = mem.name || mem.ref.slice(2);
        }
      }
      if (impactTarget !== null) {
        cards.push({
          kind: 'architect',
          eyebrow: 'Architect · Change impact',
          target: targetLabel,
          desc: 'See every job and program affected by a change.',
          run: () => {
            if (typeof window.ZL_OPEN_IMPACT === 'function') {
              window.ZL_OPEN_IMPACT(impactTarget);
            } else {
              S.setView?.('impact');
            }
          },
        });
      }
    } else if (topBatch) {
      const batchLabel = topBatch.title || topBatch.id.replace(/^(all\.)?(job|chain)\./, '');
      cards.push({
        kind: 'architect',
        eyebrow: 'Architect · Batch flow',
        target: batchLabel,
        desc: 'Walk step-by-step through batch order and dataset handoffs.',
        run: () => playInMap(topBatch.id),
      });
    } else {
      const scrItems = typeof S.getScreenItems === 'function' ? S.getScreenItems() : [];
      const bmsScreen = scrItems.find((x) => (x.raw?.bms_maps || []).length);
      if (bmsScreen) {
        cards.push({
          kind: 'architect',
          eyebrow: 'Architect · 3270 Screen',
          target: bmsScreen.name,
          desc: 'Preview the 3270 layout, backing programs, and screen flow.',
          run: () => {
            S.setView?.('screens', { skipRender: true, skipPush: true });
            S.renderScreenDetail?.(bmsScreen, scrItems, S.views?.screens);
          },
        });
      }
    }

    return cards.slice(0, 3);
  }

  // ---------- Home Ask SSE lifecycle (module-scoped so view switches abort cleanly) ----------
  let homeAskCtl = null;
  let homeAskSeq = 0;
  let homeEngObs = null;
  function disconnectHomeEngObs() {
    if (homeEngObs) {
      homeEngObs.disconnect();
      homeEngObs = null;
    }
  }
  function abortHomeAskStream() {
    homeAskSeq++;
    if (!homeAskCtl) return;
    const ctl = homeAskCtl;
    homeAskCtl = null;
    try { ctl.abort(); } catch { /* ignore */ }
    if (SERVER?.token) {
      fetch('/api/cancel', {
        method: 'POST',
        headers: { 'x-floorplan-token': SERVER.token },
      }).catch(() => {});
    }
  }
  function cancelHomeAsk() {
    disconnectHomeEngObs();
    abortHomeAskStream();
  }

  // ---------- View: Home / Starting Page ----------
  function renderHome() {
    const main = S.main;
    if (!main) return;
    ensureHomeUxStyles();
    disconnectHomeEngObs();
    cancelHomeAsk();
    // Pick busiest dataset (weighted by data links, fallback to reader+writer count)
    const dsWeights = new Map();
    for (const l of links) {
      if (l.k === 'data' && l.b && l.b.startsWith('n:ext.datasets.')) {
        dsWeights.set(l.b, (dsWeights.get(l.b) || 0) + (l.w || 1));
      }
    }
    const busiestDsNode = [...dsWeights.entries()].sort((a, b) => b[1] - a[1])[0];
    let busiestDsName = busiestDsNode ? (SC.info?.(busiestDsNode[0])?.name || '') : '';
    if (!busiestDsName && datasets.length) {
      const topDs = datasets.slice().sort((a, b) => ((b.readers?.length || 0) + (b.writers?.length || 0)) - ((a.readers?.length || 0) + (a.writers?.length || 0)))[0];
      busiestDsName = topDs?.name || '';
    }

    // Pick main sign-on / primary online transaction
    const screenByFile = new Map(screens.map((s) => [s.file, s]));
    const mainRoute = routes.find((r) => {
      const desc = ((screenByFile.get(r.f)?.name || '') + ' ' + (r.d || '')).toLowerCase();
      return /sign[- ]?on|login|main menu/.test(desc);
    }) || routes.find((r) => (r.p || '').toUpperCase() === 'CC00') || routes[0];

    // Pick richest batch flow
    const batchFlows = getDeduplicatedBatchFlows();
    const topBatch = batchFlows.slice().sort((a, b) => (b.steps?.length || 0) - (a.steps?.length || 0))[0];

    const areaNodes = nodes.filter((n) => n.id && n.id.startsWith('area.'));
    const domainCount = areaNodes.length || nodes.filter((n) => !n.parent && n.id && !n.id.startsWith('ext.')).length;
    const screenCount = screens.filter((s) => {
      const t = s.tags || [];
      return !t.includes('MQ') || t.includes('BMS') || t.includes('MFS');
    }).length;
    const jobCount = batchFlows.filter((f) => !f.id.startsWith('chain.')).length;
    const statChips = [
      { view: 'programs', count: files.length, label: files.length === 1 ? 'member' : 'members' },
      { view: 'domains', count: domainCount, label: domainCount === 1 ? 'domain' : 'domains' },
      { view: 'screens', count: screenCount, label: screenCount === 1 ? 'screen' : 'screens' },
      { view: 'batch', count: jobCount, label: jobCount === 1 ? 'batch job' : 'batch jobs' },
    ];

    const suggestions = [
      topBatch ? `How does ${topBatch.title || topBatch.id.replace(/^(all\.)?(job|chain)\./, '')} work?` : 'How does nightly batch processing work?',
      busiestDsName ? `Which programs update ${busiestDsName}?` : 'Which programs update the main datasets?',
      mainRoute ? `Trace transaction ${mainRoute.p}` : 'Trace the main online transaction flow',
    ];
    const canAsk = !!(SERVER && SERVER.token && !SC.exported);
    const engineOk = !!(SERVER && SERVER.cli && SERVER.engine);
    const renderAiOfflinePill = canAsk && !isAiHintDismissed();
    const showAiOfflinePill = renderAiOfflinePill && !engineOk;
    const homeNoteHtml = canAsk
      ? ''
      : 'Static map export — instant local search enabled (run <code>lu floorplan serve</code> for live AI Q&amp;A).';
    const aiOfflineHtml = renderAiOfflinePill ? `
      <div class="zl-ai-offline-wrap" id="zl-ai-offline-wrap"${showAiOfflinePill ? '' : ' hidden'}>
        <div class="zl-ai-pill">
          <button type="button" class="zl-ai-pill-btn" id="zl-ai-hint-toggle" aria-expanded="false" aria-controls="zl-ai-hint-pop">
            <span class="zl-ai-pill-dot" aria-hidden="true"></span>
            <span>AI Ask offline</span>
            <span aria-hidden="true">·</span>
            <span class="zl-ai-pill-setup">Setup</span>
          </button>
          <button type="button" class="zl-ai-pill-dismiss" id="zl-ai-hint-dismiss" aria-label="Dismiss AI Ask offline notice" title="Dismiss">×</button>
        </div>
        <div class="zl-ai-hint-pop" id="zl-ai-hint-pop" hidden>
          <p>Live AI Q&amp;A uses your local <code>claude</code> (Claude Code) or <code>copilot</code> (GitHub Copilot) CLI. Every map, lineage, CRUD, impact, and code search view works locally without an AI CLI.</p>
          <div class="zl-ai-hint-actions">
            <button type="button" class="zl-ai-hint-action" id="zl-ai-hint-provider">Switch AI provider</button>
          </div>
        </div>
      </div>
    ` : '';
    const busiestDsId = busiestDsNode?.[0] || '';
    const offlineQuickPicks = [
      areaNodes[0] ? { label: `Domain: ${areaNodes[0].label || areaNodes[0].id}`, run: () => openInMap('n:' + areaNodes[0].id) } : null,
      busiestDsName ? {
        label: `Dataset: ${busiestDsName}`,
        run: () => {
          const it = resourceItems().find((x) => (busiestDsId && x.id === busiestDsId) || x.name === busiestDsName || x.name.endsWith('.' + busiestDsName));
          if (it) {
            S.setView?.('resources', { skipRender: true, skipPush: true });
            S.renderResourceDetail?.(it);
          } else {
            S.setView?.('resources');
          }
        },
      } : null,
      topBatch ? { label: `Job: ${topBatch.id.replace(/^(all\.)?(job|chain)\./, '')}`, run: () => playInMap(topBatch.id) } : null,
      mainRoute ? { label: `Transaction: ${mainRoute.p}`, run: () => { const fid = 'tran.' + mainRoute.p; if (flowById.has(fid)) playInMap(fid); else openInMap('f:' + mainRoute.f); } } : null,
    ].filter(Boolean);
    const roleCards = buildRoleQuickStartCards({ busiestDsId, busiestDsName, topBatch });
    const roleCardsHtml = roleCards.length ? `
      <section class="zl-role-section" aria-label="Role-based quick starts">
        <h2 class="zl-role-heading">Quick start by role</h2>
        <div class="zl-role-grid">
          ${roleCards.map((c, idx) => `
            <button type="button" class="zl-role-card" data-role-idx="${idx}" data-role-kind="${hk(c.kind)}">
              <div class="zl-role-card-top">
                <span class="zl-role-eyebrow">${h(c.eyebrow)}</span>
                <span class="zl-role-arrow" aria-hidden="true">→</span>
              </div>
              <div class="zl-role-target" title="${hk(c.target)}">${h(c.target)}</div>
              <p class="zl-role-desc">${h(c.desc)}</p>
            </button>
          `).join('')}
        </div>
      </section>
    ` : '';
    const engineName = () => (S.currentEngineName ? S.currentEngineName() : '');
    main.innerHTML = `
      <div class="zl-home">
        <div class="zl-home-inner">
          <h1>${h(projectName)}</h1>
          <div class="zl-home-stats" aria-label="Codebase summary">
            ${statChips.map((st) => `<button type="button" class="zl-stat-chip" data-home-view="${hk(st.view)}"><strong>${st.count.toLocaleString()}</strong> ${h(st.label)}</button>`).join('<span class="zl-stat-sep" aria-hidden="true">·</span>')}
          </div>
          ${canAsk ? `
            <form class="zl-home-ask" id="zl-home-ask-form" autocomplete="off">
              <input id="zl-home-ask-input" type="text" placeholder="Ask anything about ${h(projectName)}..." aria-label="Ask a question about ${hk(projectName)}" spellcheck="false">
              <button type="button" class="zl-engine-btn" id="zl-home-engine" aria-haspopup="menu" aria-expanded="false" title="Click to choose AI provider / harness"><i></i>${h(engineName())} ▾</button>
              <button type="submit" aria-label="Submit question">${ICONS.arrow_upward}</button>
            </form>
            <div class="zl-pills-row zl-prompts" id="zl-home-prompts"${engineOk ? '' : ' hidden'}>
              ${suggestions.map((s) => `<button type="button" class="zl-sug-pill">${h(s)}</button>`).join('')}
            </div>
          ` : `
            <form class="zl-home-ask" id="zl-home-ask-form" autocomplete="off">
              <span class="zl-home-search-ico" aria-hidden="true">${ICONS.search}</span>
              <input id="zl-home-ask-input" type="text" placeholder="Search ${h(projectName)} domains, programs, datasets, screens, jobs..." aria-label="Search ${hk(projectName)} codebase" spellcheck="false">
              <button type="submit" aria-label="Open first search match">${ICONS.arrow_forward}</button>
            </form>
            <div class="zl-home-results" id="zl-home-results" aria-live="polite" hidden></div>
            <div class="zl-pills-row">
              ${offlineQuickPicks.map((p, i) => `<button type="button" class="zl-sug-pill zl-offline-pick" data-opick="${i}">${h(p.label)}</button>`).join('')}
            </div>
          `}
          ${aiOfflineHtml}
          <div class="zl-home-note" id="zl-home-note"${homeNoteHtml ? '' : ' hidden'}>${homeNoteHtml}</div>
          <div class="zl-home-answer" id="zl-home-answer" aria-live="polite" hidden></div>
          ${roleCardsHtml}
        </div>
      </div>
    `;
    const input = document.getElementById('zl-home-ask-input');
    const form = document.getElementById('zl-home-ask-form');
    const note = document.getElementById('zl-home-note');
    const answerBox = document.getElementById('zl-home-answer');
    const homeEng = document.getElementById('zl-home-engine');
    const homePrompts = document.getElementById('zl-home-prompts');
    main.querySelectorAll('[data-home-view]').forEach((btn) => {
      btn.addEventListener('click', () => S.setView?.(btn.dataset.homeView));
    });
    main.querySelectorAll('[data-role-idx]').forEach((btn) => {
      btn.addEventListener('click', () => roleCards[+btn.dataset.roleIdx]?.run());
    });
    const aiToggle = document.getElementById('zl-ai-hint-toggle');
    const aiPop = document.getElementById('zl-ai-hint-pop');
    const aiDismiss = document.getElementById('zl-ai-hint-dismiss');
    const aiWrap = document.getElementById('zl-ai-offline-wrap');
    if (aiToggle && aiPop) {
      aiToggle.addEventListener('click', () => {
        const nextOpen = aiPop.hidden;
        aiPop.hidden = !nextOpen;
        aiToggle.setAttribute('aria-expanded', nextOpen ? 'true' : 'false');
      });
    }
    if (aiDismiss && aiWrap) {
      aiDismiss.addEventListener('click', () => {
        dismissAiHint();
        aiWrap.hidden = true;
      });
    }
    if (homeEng && homePrompts && typeof MutationObserver !== 'undefined') {
      const syncPrompts = () => {
        const offline = homeEng.classList.contains('off') || !(SERVER && SERVER.cli && SERVER.engine);
        homePrompts.hidden = offline;
        if (aiWrap) {
          if (offline) {
            aiWrap.hidden = isAiHintDismissed();
          } else {
            aiWrap.hidden = true;
            if (aiPop) aiPop.hidden = true;
            if (aiToggle) aiToggle.setAttribute('aria-expanded', 'false');
          }
        }
      };
      homeEngObs = new MutationObserver(syncPrompts);
      homeEngObs.observe(homeEng, { attributes: true, attributeFilter: ['class'] });
    }
    document.getElementById('zl-ai-hint-provider')?.addEventListener('click', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      if (homeEng) S.openEngineMenu?.(homeEng);
    });
    if (!canAsk) {
      const resBox = document.getElementById('zl-home-results');
      let localMatches = [];
      const drawLocalSearch = () => {
        const q = input.value.trim().toLowerCase();
        if (!q) {
          localMatches = [];
          resBox.hidden = true;
          resBox.innerHTML = '';
          return;
        }
        const pool = S.getCmdIndex ? S.getCmdIndex() : [];
        const rank = (x) => { const l = String(x.label || '').toLowerCase(); return l === q ? 0 : l.startsWith(q) ? 1 : l.includes(q) ? 2 : 3; };
        localMatches = pool
          .filter((x) => String(x.label || '').toLowerCase().includes(q) || String(x.sub || '').toLowerCase().includes(q) || String(x.kind || '').toLowerCase().includes(q))
          .map((x, i) => [rank(x), i, x])
          .sort((a, b) => a[0] - b[0] || a[1] - b[1])
          .map((e) => e[2])
          .slice(0, 12);
        resBox.hidden = false;
        const cvEnabled = hasCodeViewer();
        resBox.innerHTML = localMatches.map((m, i) => {
          const btn = `<button type="button" class="zl-cmd-item" data-lidx="${i}">
            <span class="zl-trunc"><strong class="zl-mono">${h(m.label)}</strong> <span class="zl-cmd-sub">${h(m.sub)}</span></span>
            <span class="zl-badge muted">${h(m.kind)}</span>
          </button>`;
          if (!cvEnabled || !m.codePath) return btn;
          return `<div class="zl-cmd-row">${btn}<button type="button" class="zl-inline-code-btn zl-cmd-code-btn" data-lcode="${i}" title="View source of ${hk(m.codePath)} (Shift+Enter)" aria-label="View source of ${hk(m.label)}">${ICONS.code}</button></div>`;
        }).join('') || '<div class="zl-empty" style="padding:18px;">No matching domains, programs, datasets, or jobs.</div>';
        resBox.querySelectorAll('[data-lidx]').forEach((b) => b.addEventListener('click', () => {
          const item = localMatches[+b.dataset.lidx];
          if (item) item.run();
        }));
        resBox.querySelectorAll('[data-lcode]').forEach((b) => b.addEventListener('click', (ev) => {
          ev.preventDefault();
          ev.stopPropagation();
          const item = localMatches[+b.dataset.lcode];
          if (item && item.codePath) openCode(item.codePath, { line: item.codeLine || 1, label: item.label, triggerEl: b });
        }));
      };
      input.addEventListener('input', drawLocalSearch);
      input.addEventListener('keydown', (ev) => {
        if (ev.key === 'Escape' && input.value) {
          ev.preventDefault();
          input.value = '';
          drawLocalSearch();
        } else if (ev.key === 'Enter' && ev.shiftKey && hasCodeViewer() && localMatches[0]?.codePath) {
          ev.preventDefault();
          const first = localMatches[0];
          openCode(first.codePath, { line: first.codeLine || 1, label: first.label, triggerEl: input });
        }
      });
      form.addEventListener('submit', (ev) => {
        ev.preventDefault();
        if (localMatches[0]) localMatches[0].run();
        else S.openCmdPalette?.();
      });
      main.querySelectorAll('.zl-offline-pick').forEach((b) => {
        b.addEventListener('click', () => offlineQuickPicks[+b.dataset.opick]?.run());
      });
      return;
    }
    // A session resumes only with the provider that issued it.
    let homeSession = undefined;
    let homeSessionEngine = null;
    if (homeEng) {
      homeEng.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        S.openEngineMenu?.(homeEng);
      });
      homeEng.addEventListener('keydown', (ev) => {
        if (ev.key === 'ArrowDown') {
          ev.preventDefault();
          ev.stopPropagation();
          S.openEngineMenu?.(homeEng);
        }
      });
      S.syncEngineBadges?.();
    }
    const renderHomeAnswer = (ans) => {
      if (!answerBox.isConnected) return;
      const cvEnabled = hasCodeViewer();
      const bodyHtml = SC.md ? SC.md(ans.answer || '') : `<p>${h(ans.answer || '')}</p>`;
      const ansItems = (ans.items || []).filter((it) => it && it.id);
      const followups = (ans.followups || []).filter(Boolean);
      answerBox.hidden = false;
      answerBox.innerHTML = `
        <div class="zl-home-answer-hdr">
          <h2>${h(ans.title || 'Answer')}</h2>
          <div style="display:flex;gap:8px;align-items:center;">
            <button type="button" class="zl-btn zl-btn-ghost" id="zl-home-board">Show on map →</button>
          </div>
        </div>
        <div class="zl-home-answer-body">${bodyHtml}</div>
        ${ansItems.length ? `<div class="zl-home-chips">${ansItems.map((it) => {
          const info = SC.info?.(it.id);
          const name = info?.name || it.id;
          const mainBtn = `<button type="button" class="zl-sug-pill zl-ans-item" data-id="${hk(it.id)}">${h(name)}</button>`;
          if (cvEnabled && typeof it.id === 'string' && it.id.startsWith('f:')) {
            const p = it.id.slice(2);
            return `<span class="zl-home-chip-group">${mainBtn}<button type="button" class="zl-inline-code-btn" data-home-code="${hk(p)}" data-home-label="${hk(name)}" title="View source of ${hk(p)}" aria-label="View source of ${hk(name)}">${ICONS.code}</button></span>`;
          }
          return mainBtn;
        }).join('')}</div>` : ''}
        ${followups.length ? `<div class="zl-home-chips">${followups.map((f) => `<button type="button" class="zl-sug-pill zl-ans-follow">${h(f)}</button>`).join('')}</div>` : ''}
      `;
      document.getElementById('zl-home-board')?.addEventListener('click', () => {
        S.setView?.('map', { skipFit: true });
        try { SC.stopFlow?.(); } catch { /* ignore */ }
        SC.showBoard?.({ kind: 'Answer', icon: 'ask', title: ans.title || 'Answer', question: ans.question || '', answer: ans.answer || '', items: ans.items || [], steps: ans.steps || [], followups: ans.followups || [] });
      });
      answerBox.querySelectorAll('.zl-home-answer-body [data-ref]').forEach((chip) => {
        const ref = chip.dataset.ref;
        if (!ref) return;
        const isFile = ref.startsWith('f:');
        const openInCode = cvEnabled && isFile;
        chip.setAttribute('tabindex', '0');
        chip.setAttribute('role', 'button');
        chip.setAttribute('title', openInCode ? `View source of ${ref.slice(2)}` : `Open ${chip.textContent.trim()} on the map`);
        const activate = (ev) => {
          ev.preventDefault();
          ev.stopPropagation();
          if (openInCode) {
            openCode(ref.slice(2), { label: chip.textContent.trim(), context: `Ask · ${ans.title || 'Answer'}`, triggerEl: chip });
          } else {
            openInMap(ref);
          }
        };
        chip.addEventListener('click', activate);
        chip.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter' || ev.key === ' ') activate(ev);
        });
      });
      answerBox.querySelectorAll('.zl-ans-item').forEach((b) => {
        b.addEventListener('click', () => openInMap(b.dataset.id));
      });
      answerBox.querySelectorAll('[data-home-code]').forEach((b) => {
        b.addEventListener('click', (ev) => {
          ev.preventDefault();
          ev.stopPropagation();
          openCode(b.dataset.homeCode, { label: b.dataset.homeLabel || '', context: `Ask · ${ans.title || 'Answer'}`, triggerEl: b });
        });
      });
      answerBox.querySelectorAll('.zl-ans-follow').forEach((b) => {
        b.addEventListener('click', () => {
          const fq = b.textContent.trim();
          input.value = fq;
          submitQuestion(fq);
        });
      });
    };
    const submitQuestion = async (q) => {
      if (!q) { input.focus(); return; }
      if (!canAsk) {
        if (note) {
          note.hidden = false;
          note.innerHTML = 'Live Ask requires the local server (<code>lu floorplan serve</code>). Pick a view from the sidebar or explore the full map.';
        }
        return;
      }
      if (!(SERVER && SERVER.cli && SERVER.engine)) {
        if (note) {
          note.hidden = false;
          note.textContent = 'No AI CLI is currently available. Switch provider or install the CLI to ask live questions.';
        }
        return;
      }
      if (note) note.hidden = true;
      abortHomeAskStream();
      const ctl = new AbortController();
      homeAskCtl = ctl;
      const reqEpoch = ++homeAskSeq;
      const isCurrent = () => reqEpoch === homeAskSeq && answerBox.isConnected;
      const askEngine = SERVER.engine;
      const session = homeSessionEngine === askEngine ? homeSession : undefined;
      answerBox.hidden = false;
      answerBox.innerHTML = `
        <div class="zl-home-answer-hdr">
          <h2 id="zl-home-prog">Asking ${h(engineName())}…</h2>
          <button type="button" class="zl-btn zl-btn-ghost" id="zl-home-stop">Stop</button>
        </div>
        <div class="zl-home-answer-body"><p class="zl-mono" style="font-size:12px;color:var(--frappe-subtext0)">${h(q)}</p></div>
      `;
      document.getElementById('zl-home-stop')?.addEventListener('click', () => {
        abortHomeAskStream();
        if (answerBox.isConnected) answerBox.hidden = true;
      });
      try {
        const res = await fetch('/api/ask', {
          method: 'POST',
          signal: ctl.signal,
          headers: { 'content-type': 'application/json', 'x-floorplan-token': SERVER.token },
          body: JSON.stringify({ question: q, mode: 'ask', session, audience: window.ZL_MODE ? window.ZL_MODE() : undefined }),
        });
        if (!res.ok || !res.body) throw new Error(`Server returned ${res.status}`);
        const reader = res.body.getReader();
        const dec = new TextDecoder();
        let buf = '';
        let ans = null;
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          if (!isCurrent()) {
            try { await reader.cancel(); } catch { /* ignore */ }
            return;
          }
          buf += dec.decode(value, { stream: true });
          let idx;
          while ((idx = buf.indexOf('\n\n')) >= 0) {
            const block = buf.slice(0, idx);
            buf = buf.slice(idx + 2);
            const ev = /^event: (.*)$/m.exec(block)?.[1]?.trim();
            const rawData = /^data: (.*)$/m.exec(block)?.[1];
            if (!ev && rawData == null) continue;
            let data = null;
            if (rawData != null) {
              try { data = JSON.parse(rawData); } catch { continue; }
            }
            if (ev === 'progress') {
              if (!isCurrent()) return;
              const pEl = answerBox.querySelector('#zl-home-prog');
              if (pEl && data?.text) pEl.textContent = data.text;
            } else if (ev === 'answer') {
              ans = data;
              if (data?.session && askEngine === SERVER.engine) {
                homeSession = data.session;
                homeSessionEngine = askEngine;
              }
            } else if (ev === 'failure') {
              throw new Error(data?.message || 'Ask failed');
            }
          }
        }
        if (homeAskCtl === ctl) homeAskCtl = null;
        if (!isCurrent()) return;
        if (ans) renderHomeAnswer({ ...ans, question: q });
        else throw new Error('The answer stream closed before returning a response.');
      } catch (err) {
        if (homeAskCtl === ctl) homeAskCtl = null;
        if ((err && err.name === 'AbortError') || !isCurrent()) return;
        answerBox.innerHTML = `<div class="zl-home-answer-hdr"><h2>Unable to answer</h2></div><div class="zl-home-answer-body"><p style="color:var(--frappe-red)">${h(err?.message || 'Request failed')}</p></div>`;
      }
    };
    main.querySelectorAll('.zl-sug-pill').forEach((pill) => {
      pill.addEventListener('click', () => {
        const q = pill.textContent.trim();
        input.value = q;
        if (canAsk && SERVER && SERVER.cli && SERVER.engine) {
          submitQuestion(q);
        } else {
          input.focus();
          if (!canAsk && note) {
            note.hidden = false;
            note.innerHTML = 'Live Ask requires the local server (<code>lu floorplan serve</code>).';
          }
        }
      });
    });
    form.addEventListener('submit', (ev) => {
      ev.preventDefault();
      submitQuestion(input.value.trim());
    });
  }

  S.cancelHomeAsk = cancelHomeAsk;
  S.registerView('home', renderHome);
})();
