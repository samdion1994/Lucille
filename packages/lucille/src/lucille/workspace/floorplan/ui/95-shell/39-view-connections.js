// lucille: Stitch shell Connections & Path Finder + 1-2 Hop Neighborhood Explorer view.
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;
  const {
    SC,
    h,
    hk,
    ICONS,
    files,
    openInMap,
    playInMap,
    hasCodeViewer,
    openCode,
    resourceSourceInfo,
    bindRowActivation,
  } = S;

  const connState = {
    tab: 'path', // 'path' | 'neighborhood'
    fromQuery: '',
    toQuery: '',
    fromId: '',
    toId: '',
    nbTargetQuery: '',
    nbTargetId: '',
    nbHops: 2,
  };

  function getRel() {
    return S.rel || window.ZL_REL || null;
  }

  function kindBadgeCls(kind) {
    switch (kind) {
      case 'resource': return 'green';
      case 'jcl':
      case 'batch': return 'peach';
      case 'transaction':
      case 'screen': return 'blue';
      case 'domain': return 'yellow';
      case 'copybook': return 'blue';
      default: return '';
    }
  }

  function kindLabel(ent) {
    if (!ent) return '';
    if (ent.kind === 'domain') return 'Domain';
    if (ent.kind === 'resource') return ent.lang || 'Resource';
    if (ent.kind === 'transaction') return 'Transaction';
    if (ent.kind === 'batch') return ent.lang === 'CHAIN' ? 'Batch Chain' : 'Batch Job';
    if (ent.kind === 'copybook') return 'Copybook';
    if (ent.kind === 'jcl') return 'JCL';
    if (ent.kind === 'screen') return 'Screen';
    return ent.lang || 'Program';
  }

  function formatEntityOption(ent) {
    return `${ent.label} · ${kindLabel(ent)} [${ent.id}]`;
  }

  function parseEntityInput(rawValue) {
    const rel = getRel();
    if (!rel) return '';
    const raw = String(rawValue || '').trim();
    if (!raw) return '';
    // Match trailing "[id]" written by datalist option selection
    const bracketMatch = raw.match(/\[([^\]]+)\]\s*$/);
    if (bracketMatch) {
      const resolved = rel.resolveEntityId(bracketMatch[1]);
      if (resolved) return resolved;
    }
    const direct = rel.resolveEntityId(raw);
    if (direct) return direct;
    // Match prefix before " · "
    const beforeDot = raw.split(' · ')[0].trim();
    if (beforeDot && beforeDot !== raw) {
      const byPrefix = rel.resolveEntityId(beforeDot);
      if (byPrefix) return byPrefix;
    }
    // Substring fallback on label or path
    const low = raw.toLowerCase();
    const list = rel.allEntities();
    const starts = list.find((e) => e.label.toLowerCase().startsWith(low));
    if (starts) return starts.id;
    const contains = list.find(
      (e) => e.label.toLowerCase().includes(low) || String(e.sub || '').toLowerCase().includes(low)
    );
    return contains ? contains.id : '';
  }

  function sourceForEntity(ent) {
    if (!ent) return null;
    if (ent.path) return { path: ent.path, line: 1, label: ent.label };
    if (ent.resourceItem && typeof resourceSourceInfo === 'function') {
      return resourceSourceInfo(ent.resourceItem);
    }
    return null;
  }

  function inspectEntity(ent, returnFn) {
    if (!ent) return;
    const back = returnFn || (() => {
      S.setView?.('connections');
    });
    const backLabel = 'Back to Connections';

    if (ent.kind === 'resource') {
      if (ent.resourceItem && typeof S.renderResourceDetail === 'function') {
        S.renderResourceDetail(ent.resourceItem, back, backLabel);
        return;
      }
      if (typeof window.ZL_OPEN_LINEAGE === 'function') {
        window.ZL_OPEN_LINEAGE(ent.label);
        return;
      }
      openInMap(ent.id);
      return;
    }

    if (ent.kind === 'domain') {
      if (typeof S.renderDomainDetail === 'function') {
        S.renderDomainDetail(ent.domainId, back, backLabel);
        return;
      }
      openInMap(ent.id);
      return;
    }

    if (ent.kind === 'transaction') {
      if (typeof S.renderTransactionDetail === 'function') {
        S.renderTransactionDetail(ent.route?.p || ent.label, back, backLabel);
        return;
      }
      if (ent.flowId) {
        playInMap(ent.flowId);
        return;
      }
      if (ent.path) {
        openInMap('f:' + ent.path);
        return;
      }
    }

    if (ent.kind === 'batch') {
      if (typeof S.renderBatchDetail === 'function') {
        S.renderBatchDetail(ent.flowId || ent.label, back, backLabel);
        return;
      }
      if (ent.flowId) {
        playInMap(ent.flowId);
        return;
      }
    }

    if (ent.path && typeof S.renderProgramDetail === 'function') {
      const fileRec = (files || []).find((f) => f.p === ent.path);
      S.renderProgramDetail({
        path: ent.path,
        name: fileRec?.name || ent.label,
        lang: (fileRec?.l || fileRec?.kind || ent.lang || '').toUpperCase(),
        desc: fileRec?.d || '',
        loc: fileRec?.loc || 0,
      }, back, backLabel);
      return;
    }

    openInMap(ent.id);
  }

  function buildStarterPairs(rel) {
    const entities = rel.allEntities();
    const pairs = [];
    const seen = new Set();
    const tryAdd = (a, b, tag) => {
      if (!a || !b || a.id === b.id) return false;
      const key = `${a.id}\u0000${b.id}`;
      if (seen.has(key)) return false;
      const res = rel.findShortestPath(a.id, b.id, { maxDepth: 6 });
      if (!res.found || res.hops.length < 1) return false;
      seen.add(key);
      pairs.push({
        from: a,
        to: b,
        tag,
        hops: res.hops.length,
        undirected: Boolean(res.undirectedFallback),
      });
      return true;
    };

    const txs = entities.filter((e) => e.kind === 'transaction');
    const batches = entities.filter((e) => e.kind === 'batch');
    const resources = entities.filter((e) => e.kind === 'resource');
    const programs = entities.filter((e) => e.kind === 'program');
    const copybooks = entities.filter((e) => e.kind === 'copybook');

    // 1. Transaction -> Resource (DB2/IMS/VSAM)
    outerTx:
    for (const tx of txs.slice(0, 6)) {
      for (const res of resources.slice(0, 10)) {
        if (tryAdd(tx, res, 'Transaction → Data')) break outerTx;
      }
    }

    // 2. Batch job -> called program or accessed data store
    outerBatch:
    for (const b of batches.slice(0, 6)) {
      for (const p of programs.slice(0, 10)) {
        if (tryAdd(b, p, 'Batch → Program')) break outerBatch;
      }
      for (const res of resources.slice(0, 8)) {
        if (tryAdd(b, res, 'Batch → Data')) break outerBatch;
      }
    }

    // 3. Program -> Program (or Program -> Copybook / Resource)
    outerProg:
    for (let i = 0; i < Math.min(programs.length, 6) && pairs.length < 3; i++) {
      for (let j = i + 1; j < Math.min(programs.length, 10) && pairs.length < 3; j++) {
        if (tryAdd(programs[i], programs[j], 'Program ↔ Program')) break outerProg;
      }
    }
    if (pairs.length < 3) {
      for (const p of programs.slice(0, 6)) {
        for (const c of copybooks.slice(0, 6)) {
          if (pairs.length >= 3) break;
          tryAdd(p, c, 'Program → Copybook');
        }
        for (const r of resources.slice(0, 6)) {
          if (pairs.length >= 3) break;
          tryAdd(p, r, 'Program → Store');
        }
      }
    }

    return pairs.slice(0, 3);
  }

  function pickDefaultNeighborhoodEntity(rel) {
    const entities = rel.allEntities();
    if (!entities.length) return null;
    // Prefer a connected program, transaction, or resource
    let best = entities[0];
    let bestDeg = -1;
    for (const ent of entities.slice(0, 80)) {
      if (ent.kind === 'domain') continue;
      const nb = rel.neighborhoodOf(ent.id, 1);
      const deg = (nb.upstream?.length || 0) + (nb.downstream?.length || 0);
      if (deg > bestDeg) {
        bestDeg = deg;
        best = ent;
      }
      if (deg >= 4 && ent.kind === 'program') break;
    }
    return best;
  }

  function renderPathResultHtml(rel, cvEnabled) {
    if (!connState.fromId && !connState.toId) {
      return '<div class="zl-conn-empty">Pick two items above (or click a starter pair) to trace how they connect across calls, copybooks, jobs, transactions, and data stores.</div>';
    }
    if (!connState.fromId || !connState.toId) {
      const missing = !connState.fromId ? 'Start (A)' : 'Target (B)';
      return `<div class="zl-conn-empty">Select a valid <strong>${h(missing)}</strong> item to compute the shortest connection path.</div>`;
    }
    const pathRes = rel.findShortestPath(connState.fromId, connState.toId);
    const fromEnt = rel.resolveEntity(connState.fromId);
    const toEnt = rel.resolveEntity(connState.toId);
    if (!pathRes.found) {
      return `
        <div class="zl-conn-banner is-none" role="status">
          <span class="zl-badge peach">No path found</span>
          <span>No call, include, flow, or shared-resource path connects <strong>${h(fromEnt?.label || connState.fromId)}</strong> and <strong>${h(toEnt?.label || connState.toId)}</strong>.</span>
        </div>
      `;
    }

    const hopCount = pathRes.hops.length;
    const isSame = hopCount === 0;
    const isUndirected = Boolean(pathRes.undirectedFallback);
    const bannerCls = isSame ? 'is-direct' : isUndirected ? 'is-shared' : 'is-direct';
    const bannerBadge = isSame
      ? '<span class="zl-badge green">Same item</span>'
      : isUndirected
        ? `<span class="zl-badge peach">Shared-resource / undirected · ${hopCount} ${hopCount === 1 ? 'hop' : 'hops'}</span>`
        : `<span class="zl-badge green">Direct path · ${hopCount} ${hopCount === 1 ? 'hop' : 'hops'}</span>`;
    const bannerText = isSame
      ? `Both inputs point to <strong>${h(fromEnt?.label || '')}</strong>.`
      : isUndirected
        ? `Connected indirectly across a shared resource, copybook, or common caller (arrows show actual direction of each edge).`
        : `Direct execution or data dependency path from <strong>${h(fromEnt?.label || '')}</strong> to <strong>${h(toEnt?.label || '')}</strong>.`;

    const chainParts = [];
    pathRes.nodes.forEach((ent, idx) => {
      const src = cvEnabled ? sourceForEntity(ent) : null;
      const roleCls = idx === 0 ? 'is-start' : idx === pathRes.nodes.length - 1 ? 'is-end' : '';
      chainParts.push(`
        <div class="zl-conn-node ${roleCls}" data-conn-node-id="${hk(ent.id)}">
          <div class="zl-conn-node-top">
            <span class="zl-badge ${kindBadgeCls(ent.kind)}">${h(kindLabel(ent))}</span>
            <span class="zl-conn-step-idx">#${idx + 1}</span>
          </div>
          <div class="zl-conn-node-name zl-mono" title="${hk(ent.label)}">${h(ent.label)}</div>
          <div class="zl-conn-node-sub zl-trunc" title="${hk(ent.sub || '')}">${h(ent.sub || '')}</div>
          <div class="zl-conn-node-actions">
            <button type="button" class="zl-conn-mini-btn" data-conn-inspect="${hk(ent.id)}">Inspect</button>
            ${src ? `<button type="button" class="zl-conn-mini-btn" data-conn-source-path="${hk(src.path)}" data-conn-source-line="${hk(String(src.line || 1))}" data-conn-source-label="${hk(src.label || ent.label)}">Source</button>` : ''}
            <button type="button" class="zl-conn-mini-btn" data-conn-nb="${hk(ent.id)}">Neighborhood</button>
          </div>
        </div>
      `);
      if (idx < pathRes.hops.length) {
        const hop = pathRes.hops[idx];
        const isRev = hop.direction === 'in';
        chainParts.push(`
          <div class="zl-conn-edge ${isRev ? 'is-rev' : 'is-fwd'}" title="${hk(isRev ? `${hop.label} (reverse edge)` : hop.label)}">
            <span class="zl-conn-edge-arrow" aria-hidden="true">${isRev ? '←' : '→'}</span>
            <span class="zl-conn-edge-label">${h(hop.label)}</span>
          </div>
        `);
      }
    });

    return `
      <div class="zl-conn-banner ${bannerCls}" role="status">
        ${bannerBadge}
        <span>${bannerText}</span>
      </div>
      <div class="zl-conn-chain" id="zl-conn-chain">
        ${chainParts.join('')}
      </div>
    `;
  }

  function renderNeighborhoodSideList(items, dirLabel, emptyMsg) {
    if (!items.length) {
      return `<div class="zl-nb-empty">${h(emptyMsg)}</div>`;
    }
    return items.map((rec) => {
      const ent = rec.entity;
      return `
        <div class="zl-nb-row" tabindex="0" role="button" data-nb-center="${hk(ent.id)}" title="Center neighborhood on ${hk(ent.label)}">
          <div class="zl-nb-row-main">
            <span class="zl-badge ${kindBadgeCls(ent.kind)}">${h(kindLabel(ent))}</span>
            <span class="zl-mono zl-nb-row-name zl-trunc" title="${hk(ent.label)}">${h(ent.label)}</span>
            <span class="zl-badge muted">${rec.hop} ${rec.hop === 1 ? 'hop' : 'hops'} · ${h(rec.label || dirLabel)}</span>
          </div>
          <div class="zl-nb-row-actions">
            <button type="button" class="zl-conn-mini-btn" data-nb-center-btn="${hk(ent.id)}" data-stop-row="1">Center</button>
            <button type="button" class="zl-conn-mini-btn" data-nb-inspect-btn="${hk(ent.id)}" data-stop-row="1">Inspect</button>
          </div>
        </div>
      `;
    }).join('');
  }

  function renderConnections() {
    const main = S.main;
    if (!main) return;
    const rel = getRel();
    if (!rel) {
      main.innerHTML = '<div class="zl-page"><div class="zl-empty">Relationship engine is not loaded.</div></div>';
      return;
    }

    const cvEnabled = hasCodeViewer();
    const entities = rel.allEntities();
    const starterPairs = buildStarterPairs(rel);

    if (connState.tab === 'neighborhood' && !connState.nbTargetId) {
      const def = pickDefaultNeighborhoodEntity(rel);
      if (def) {
        connState.nbTargetId = def.id;
        connState.nbTargetQuery = def.label;
      }
    }

    const datalistOptions = entities.slice(0, 600).map(
      (ent) => `<option value="${hk(formatEntityOption(ent))}"></option>`
    ).join('');

    const isPathTab = connState.tab !== 'neighborhood';
    let bodyHtml = '';

    if (isPathTab) {
      bodyHtml = `
        <section class="zl-conn-panel" id="zl-conn-path-panel" aria-label="Path Finder">
          <form class="zl-conn-form" id="zl-conn-form" autocomplete="off">
            <div class="zl-conn-field">
              <label for="zl-conn-from">From (A)</label>
              <input id="zl-conn-from" class="zl-conn-input" type="text" list="zl-conn-entities" placeholder="Program, transaction, job, dataset, domain…" value="${hk(connState.fromQuery)}" autocomplete="off" spellcheck="false">
            </div>
            <button type="button" id="zl-conn-swap" class="zl-conn-swap" title="Swap A and B" aria-label="Swap A and B">⇄</button>
            <div class="zl-conn-field">
              <label for="zl-conn-to">To (B)</label>
              <input id="zl-conn-to" class="zl-conn-input" type="text" list="zl-conn-entities" placeholder="Program, copybook, DB2 table, dataset…" value="${hk(connState.toQuery)}" autocomplete="off" spellcheck="false">
            </div>
            <button type="submit" id="zl-conn-find" class="zl-mock-primary-btn">Find Connection</button>
          </form>
          ${starterPairs.length ? `
            <div class="zl-conn-starters" id="zl-conn-starters">
              <span class="zl-conn-starters-lbl">Try a starter pair:</span>
              ${starterPairs.map((p, idx) => `
                <button type="button" class="zl-conn-starter" data-starter-idx="${idx}" title="${hk(`${p.from.label} to ${p.to.label} (${p.hops} hops)`)}">
                  <span class="zl-mono">${h(p.from.label)}</span>
                  <span aria-hidden="true">→</span>
                  <span class="zl-mono">${h(p.to.label)}</span>
                  <span class="zl-conn-starter-tag">${h(p.tag)}</span>
                </button>
              `).join('')}
            </div>
          ` : ''}
          <div id="zl-conn-result" class="zl-conn-result">
            ${renderPathResultHtml(rel, cvEnabled)}
          </div>
        </section>
      `;
    } else {
      const nb = connState.nbTargetId ? rel.neighborhoodOf(connState.nbTargetId, connState.nbHops) : null;
      const center = nb?.center || null;
      const centerSrc = cvEnabled && center ? sourceForEntity(center) : null;
      const svgHtml = center ? rel.renderNeighborhoodSvg(nb, { idPrefix: 'zl-nb-main' }) : '';
      bodyHtml = `
        <section class="zl-conn-panel" id="zl-conn-nb-panel" aria-label="Neighborhood Explorer">
          <form class="zl-nb-controls" id="zl-nb-form" autocomplete="off">
            <div class="zl-conn-field zl-nb-target-field">
              <label for="zl-nb-target">Focus item</label>
              <input id="zl-nb-target" class="zl-conn-input" type="text" list="zl-conn-entities" placeholder="Pick any program, copybook, transaction, job, or store…" value="${hk(connState.nbTargetQuery)}" autocomplete="off" spellcheck="false">
            </div>
            <div class="zl-nb-depth-group" role="group" aria-label="Hop depth">
              <button type="button" class="zl-conn-tab${connState.nbHops === 1 ? ' active' : ''}" data-nb-hops="1" aria-pressed="${connState.nbHops === 1 ? 'true' : 'false'}">1 hop</button>
              <button type="button" class="zl-conn-tab${connState.nbHops === 2 ? ' active' : ''}" data-nb-hops="2" aria-pressed="${connState.nbHops === 2 ? 'true' : 'false'}">2 hops</button>
            </div>
            <button type="submit" id="zl-nb-explore" class="zl-mock-primary-btn">Explore</button>
          </form>
          ${center ? `
            <div class="zl-nb-focus-bar" id="zl-nb-focus-bar">
              <div class="zl-nb-focus-info">
                <span class="zl-badge ${kindBadgeCls(center.kind)}">${h(kindLabel(center))}</span>
                <strong class="zl-mono">${h(center.label)}</strong>
                <span class="zl-cell-muted zl-trunc">${h(center.sub || '')}</span>
              </div>
              <div class="zl-nb-focus-actions">
                <button type="button" class="zl-back-btn" id="zl-nb-inspect">Inspect →</button>
                ${centerSrc ? `<button type="button" class="zl-back-btn" id="zl-nb-source">${ICONS.code}<span>Source</span></button>` : ''}
                <button type="button" class="zl-back-btn" id="zl-nb-find-path">Find Path</button>
                ${SC.exists?.(center.id) ? `<button type="button" class="zl-back-btn" id="zl-nb-open-map">Open in Map →</button>` : ''}
              </div>
            </div>
            <div class="zl-nb-canvas-wrap" id="zl-nb-canvas-wrap">
              ${svgHtml}
            </div>
            <div class="zl-nb-lists">
              <div class="zl-nb-col">
                <h2>Upstream (${nb.upstream.length})</h2>
                <div class="zl-nb-list" id="zl-nb-upstream-list">
                  ${renderNeighborhoodSideList(nb.upstream, 'upstream', 'No upstream callers, includers, or entry points.')}
                </div>
              </div>
              <div class="zl-nb-col">
                <h2>Downstream (${nb.downstream.length})</h2>
                <div class="zl-nb-list" id="zl-nb-downstream-list">
                  ${renderNeighborhoodSideList(nb.downstream, 'downstream', 'No downstream calls, copybooks, or data stores.')}
                </div>
              </div>
            </div>
          ` : '<div class="zl-conn-empty">Choose any program, copybook, transaction, batch job, domain, or data store to explore its 1–2 hop neighborhood.</div>'}
        </section>
      `;
    }

    main.innerHTML = `
      <div class="zl-page zl-conn-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Connections</h1>
            <p>Find how any two components connect or explore a focused 1–2 hop neighborhood</p>
          </div>
          <div class="zl-conn-tabs" role="tablist" aria-label="Connections mode">
            <button type="button" role="tab" class="zl-conn-tab${isPathTab ? ' active' : ''}" data-conn-tab="path" aria-selected="${isPathTab ? 'true' : 'false'}">Path Finder</button>
            <button type="button" role="tab" class="zl-conn-tab${!isPathTab ? ' active' : ''}" data-conn-tab="neighborhood" aria-selected="${!isPathTab ? 'true' : 'false'}">Neighborhood (1–2 Hops)</button>
          </div>
        </header>
        <datalist id="zl-conn-entities">${datalistOptions}</datalist>
        ${bodyHtml}
      </div>
    `;

    // Tab switching
    main.querySelectorAll('[data-conn-tab]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const next = btn.dataset.connTab === 'neighborhood' ? 'neighborhood' : 'path';
        if (next !== connState.tab) {
          connState.tab = next;
          renderConnections();
        }
      });
    });

    if (isPathTab) {
      const fromInput = document.getElementById('zl-conn-from');
      const toInput = document.getElementById('zl-conn-to');
      const form = document.getElementById('zl-conn-form');
      const runSearch = () => {
        connState.fromQuery = fromInput ? fromInput.value.trim() : '';
        connState.toQuery = toInput ? toInput.value.trim() : '';
        connState.fromId = parseEntityInput(connState.fromQuery);
        connState.toId = parseEntityInput(connState.toQuery);
        const fEnt = connState.fromId ? rel.resolveEntity(connState.fromId) : null;
        const tEnt = connState.toId ? rel.resolveEntity(connState.toId) : null;
        if (fEnt) connState.fromQuery = fEnt.label;
        if (tEnt) connState.toQuery = tEnt.label;
        renderConnections();
      };
      form?.addEventListener('submit', (ev) => {
        ev.preventDefault?.();
        runSearch();
      });
      document.getElementById('zl-conn-swap')?.addEventListener('click', () => {
        const prevFromQ = fromInput ? fromInput.value : connState.fromQuery;
        const prevToQ = toInput ? toInput.value : connState.toQuery;
        connState.fromQuery = prevToQ;
        connState.toQuery = prevFromQ;
        connState.fromId = parseEntityInput(connState.fromQuery);
        connState.toId = parseEntityInput(connState.toQuery);
        renderConnections();
      });
      main.querySelectorAll('[data-starter-idx]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const pair = starterPairs[+btn.dataset.starterIdx];
          if (!pair) return;
          connState.fromId = pair.from.id;
          connState.toId = pair.to.id;
          connState.fromQuery = pair.from.label;
          connState.toQuery = pair.to.label;
          renderConnections();
        });
      });

      // Path node actions
      main.querySelectorAll('[data-conn-inspect]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const ent = rel.resolveEntity(btn.dataset.connInspect);
          inspectEntity(ent, renderConnections);
        });
      });
      main.querySelectorAll('[data-conn-source-path]').forEach((btn) => {
        btn.addEventListener('click', () => {
          openCode(btn.dataset.connSourcePath, {
            line: +btn.dataset.connSourceLine || 1,
            label: btn.dataset.connSourceLabel || '',
            triggerEl: btn,
          });
        });
      });
      main.querySelectorAll('[data-conn-nb]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const ent = rel.resolveEntity(btn.dataset.connNb);
          if (!ent) return;
          connState.tab = 'neighborhood';
          connState.nbTargetId = ent.id;
          connState.nbTargetQuery = ent.label;
          renderConnections();
        });
      });
    } else {
      const targetInput = document.getElementById('zl-nb-target');
      document.getElementById('zl-nb-form')?.addEventListener('submit', (ev) => {
        ev.preventDefault?.();
        const raw = targetInput ? targetInput.value.trim() : '';
        const id = parseEntityInput(raw);
        const ent = id ? rel.resolveEntity(id) : null;
        connState.nbTargetId = id;
        connState.nbTargetQuery = ent ? ent.label : raw;
        renderConnections();
      });
      main.querySelectorAll('[data-nb-hops]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const nextHops = +btn.dataset.nbHops === 1 ? 1 : 2;
          if (nextHops !== connState.nbHops) {
            connState.nbHops = nextHops;
            renderConnections();
          }
        });
      });

      const centerEnt = connState.nbTargetId ? rel.resolveEntity(connState.nbTargetId) : null;
      document.getElementById('zl-nb-inspect')?.addEventListener('click', () => {
        if (centerEnt) inspectEntity(centerEnt, renderConnections);
      });
      document.getElementById('zl-nb-source')?.addEventListener('click', (ev) => {
        const src = sourceForEntity(centerEnt);
        if (src) openCode(src.path, { line: src.line || 1, label: src.label || centerEnt.label, triggerEl: ev.currentTarget });
      });
      document.getElementById('zl-nb-find-path')?.addEventListener('click', () => {
        if (!centerEnt) return;
        connState.tab = 'path';
        connState.fromId = centerEnt.id;
        connState.fromQuery = centerEnt.label;
        renderConnections();
      });
      document.getElementById('zl-nb-open-map')?.addEventListener('click', () => {
        if (centerEnt) openInMap(centerEnt.id);
      });

      const recenterOn = (id) => {
        const ent = rel.resolveEntity(id);
        if (!ent) return;
        if (centerEnt && ent.id === centerEnt.id) {
          inspectEntity(ent, renderConnections);
          return;
        }
        connState.nbTargetId = ent.id;
        connState.nbTargetQuery = ent.label;
        renderConnections();
      };

      // Interactive SVG nodes (click + Enter/Space)
      main.querySelectorAll('.zl-nb-node[data-nb-id]').forEach((g) => {
        g.addEventListener('click', () => recenterOn(g.dataset.nbId));
        g.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter' || ev.key === ' ') {
            ev.preventDefault?.();
            recenterOn(g.dataset.nbId);
          }
        });
      });

      // Upstream/Downstream list interactions
      bindRowActivation(main, '.zl-nb-row[data-nb-center]', (el) => {
        recenterOn(el.dataset.nbCenter);
      });
      main.querySelectorAll('[data-nb-center-btn]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation?.();
          recenterOn(btn.dataset.nbCenterBtn);
        });
      });
      main.querySelectorAll('[data-nb-inspect-btn]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation?.();
          const ent = rel.resolveEntity(btn.dataset.nbInspectBtn);
          inspectEntity(ent, renderConnections);
        });
      });
    }
  }

  window.ZL_OPEN_CONNECTIONS = (fromId = '', toId = '') => {
    const rel = getRel();
    connState.tab = 'path';
    if (fromId) {
      const resolvedFrom = rel ? (rel.resolveEntityId(fromId) || parseEntityInput(fromId)) : '';
      const fromEnt = resolvedFrom && rel ? rel.resolveEntity(resolvedFrom) : null;
      connState.fromId = resolvedFrom;
      connState.fromQuery = fromEnt ? fromEnt.label : String(fromId);
    }
    if (toId) {
      const resolvedTo = rel ? (rel.resolveEntityId(toId) || parseEntityInput(toId)) : '';
      const toEnt = resolvedTo && rel ? rel.resolveEntity(resolvedTo) : null;
      connState.toId = resolvedTo;
      connState.toQuery = toEnt ? toEnt.label : String(toId);
    } else if (fromId && !toId) {
      connState.toId = '';
      connState.toQuery = '';
    }
    S.setView?.('connections');
    return true;
  };

  window.ZL_OPEN_NEIGHBORHOOD = (entityId = '', hops) => {
    const rel = getRel();
    connState.tab = 'neighborhood';
    if (hops === 1 || hops === 2) connState.nbHops = hops;
    if (entityId) {
      const resolved = rel ? (rel.resolveEntityId(entityId) || parseEntityInput(entityId)) : '';
      const ent = resolved && rel ? rel.resolveEntity(resolved) : null;
      connState.nbTargetId = resolved;
      connState.nbTargetQuery = ent ? ent.label : String(entityId);
    }
    S.setView?.('connections');
    return true;
  };

  S.registerView('connections', renderConnections);
})();
