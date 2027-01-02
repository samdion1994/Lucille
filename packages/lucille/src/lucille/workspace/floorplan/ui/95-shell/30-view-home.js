// lucille: Home view and inline Ask SSE lifecycle.
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;
  const {
    SC,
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

  // ---------- Home Ask SSE lifecycle (module-scoped so view switches abort cleanly) ----------
  let homeAskCtl = null;
  let homeAskSeq = 0;
  function cancelHomeAsk() {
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

  // ---------- View: Home / Starting Page ----------
  function renderHome() {
    const main = S.main;
    if (!main) return;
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
    const kbdBtn = '<button type="button" class="zl-inline-kbd" id="zl-home-cmd">Ctrl+K</button>';
    const homeNoteHtml = canAsk
      ? (engineOk
          ? `Press ${kbdBtn} anytime to search across the codebase.`
          : `No AI CLI detected — click the provider pill above to switch, or press ${kbdBtn} to jump anywhere.`)
      : `Static map export — instant local search enabled (or run <code>lu floorplan serve</code> for live AI Q&amp;A). Press ${kbdBtn} anywhere.`;
    const busiestDsId = busiestDsNode?.[0] || '';
    const offlineQuickPicks = [
      areaNodes[0] ? { label: `Domain: ${areaNodes[0].label || areaNodes[0].id}`, run: () => openInMap('n:' + areaNodes[0].id) } : null,
      busiestDsName ? {
        label: `Dataset: ${busiestDsName}`,
        run: () => {
          const it = resourceItems().find((x) => (busiestDsId && x.id === busiestDsId) || x.name === busiestDsName || x.name.endsWith('.' + busiestDsName));
          if (it) {
            S.setView?.('resources');
            S.renderResourceDetail?.(it, S.views.resources);
          } else {
            S.setView?.('resources');
          }
        },
      } : null,
      topBatch ? { label: `Job: ${topBatch.id.replace(/^(all\.)?(job|chain)\./, '')}`, run: () => playInMap(topBatch.id) } : null,
      mainRoute ? { label: `Transaction: ${mainRoute.p}`, run: () => { const fid = 'tran.' + mainRoute.p; if (flowById.has(fid)) playInMap(fid); else openInMap('f:' + mainRoute.f); } } : null,
    ].filter(Boolean);
    const engineName = () => (S.currentEngineName ? S.currentEngineName() : '');
    const quickActionsHtml = `
      <div class="zl-home-quick-actions" role="group" aria-label="Search and jump actions">
        <button type="button" class="zl-home-action-pill is-primary" id="zl-home-code-search-btn" title="Search source code across all files (Ctrl+Shift+F)">
          ${ICONS.code}
          <span>Search Source Code</span>
          <span class="zl-home-action-kbd">Ctrl+Shift+F</span>
        </button>
        <button type="button" class="zl-home-action-pill" id="zl-home-quick-jump-btn" title="Quick jump to any domain, program, resource, screen, or job (Ctrl+K)">
          ${ICONS.search}
          <span>Quick Jump</span>
          <span class="zl-home-action-kbd">Ctrl+K</span>
        </button>
      </div>
    `;
    const workflowsHtml = `
      <section class="zl-home-workflows" id="zl-home-workflows" aria-label="Start Exploring">
        <div class="zl-home-wf-kicker">Start Exploring</div>
        <div class="zl-home-wf-grid">
          <button type="button" class="zl-home-wf-card" data-home-view="programs">
            <span class="zl-home-wf-ico">${ICONS.terminal}</span>
            <span class="zl-home-wf-title">Explore Programs &amp; Source</span>
            <span class="zl-home-wf-desc">Browse COBOL, JCL, PL/I, HLASM &amp; definitions and hover any symbol in source.</span>
            <span class="zl-home-wf-cta">Open Programs →</span>
          </button>
          <button type="button" class="zl-home-wf-card" data-home-view="lineage">
            <span class="zl-home-wf-ico">${ICONS.lineage}</span>
            <span class="zl-home-wf-title">Trace Data Lineage &amp; Impact</span>
            <span class="zl-home-wf-desc">Follow dataset, DB2 &amp; IMS data flows end to end and check change blast radius.</span>
            <span class="zl-home-wf-cta">Trace Lineage →</span>
          </button>
          <button type="button" class="zl-home-wf-card" data-home-view="map">
            <span class="zl-home-wf-ico">${ICONS.map}</span>
            <span class="zl-home-wf-title">Walk Interactive Flows &amp; Map</span>
            <span class="zl-home-wf-desc">Explore business domains, 3270 screens, CICS transactions &amp; batch jobs visually.</span>
            <span class="zl-home-wf-cta">Open Full Map →</span>
          </button>
        </div>
      </section>
    `;
    main.innerHTML = `
      <div class="zl-home">
        <div class="zl-home-inner">
          <h1>${h(projectName)}</h1>
          <div class="zl-home-stats" aria-label="Codebase summary">
            ${statChips.map((st) => `<button type="button" class="zl-stat-chip" data-home-view="${hk(st.view)}"><strong>${st.count.toLocaleString()}</strong> ${h(st.label)}</button>`).join('')}
          </div>
          ${canAsk ? `
            <form class="zl-home-ask" id="zl-home-ask-form" autocomplete="off">
              <input id="zl-home-ask-input" type="text" placeholder="Ask anything about ${h(projectName)}..." aria-label="Ask a question about ${hk(projectName)}" spellcheck="false">
              <button type="button" class="zl-engine-btn" id="zl-home-engine" aria-haspopup="menu" aria-expanded="false" title="Click to choose AI provider / harness"><i></i>${h(engineName())} ▾</button>
              <button type="submit" aria-label="Submit question">${ICONS.arrow_upward}</button>
            </form>
            ${quickActionsHtml}
            <div class="zl-pills-row">
              ${suggestions.map((s) => `<button type="button" class="zl-sug-pill">${h(s)}</button>`).join('')}
            </div>
          ` : `
            <form class="zl-home-ask" id="zl-home-ask-form" autocomplete="off">
              <span class="zl-home-search-ico" aria-hidden="true">${ICONS.search}</span>
              <input id="zl-home-ask-input" type="text" placeholder="Search ${h(projectName)} domains, programs, datasets, screens, jobs..." aria-label="Search ${hk(projectName)} codebase" spellcheck="false">
              <button type="submit" aria-label="Open first search match">${ICONS.arrow_forward}</button>
            </form>
            ${quickActionsHtml}
            <div class="zl-home-results" id="zl-home-results" aria-live="polite" hidden></div>
            <div class="zl-pills-row">
              ${offlineQuickPicks.map((p, i) => `<button type="button" class="zl-sug-pill zl-offline-pick" data-opick="${i}">${h(p.label)}</button>`).join('')}
            </div>
          `}
          <div class="zl-home-note" id="zl-home-note">${homeNoteHtml}</div>
          <div class="zl-home-answer" id="zl-home-answer" aria-live="polite" hidden></div>
          ${workflowsHtml}
        </div>
      </div>
    `;
    const input = document.getElementById('zl-home-ask-input');
    const form = document.getElementById('zl-home-ask-form');
    const note = document.getElementById('zl-home-note');
    const answerBox = document.getElementById('zl-home-answer');
    const homeEng = document.getElementById('zl-home-engine');
    main.querySelectorAll('[data-home-view]').forEach((btn) => {
      btn.addEventListener('click', () => S.setView?.(btn.dataset.homeView));
    });
    document.getElementById('zl-home-cmd')?.addEventListener('click', () => S.openCmdPalette?.());
    document.getElementById('zl-home-quick-jump-btn')?.addEventListener('click', () => S.openCmdPalette?.());
    document.getElementById('zl-home-code-search-btn')?.addEventListener('click', (ev) => {
      const prefill = !canAsk && input && typeof input.value === 'string' ? input.value.trim() : '';
      const triggerEl = ev.currentTarget;
      if (typeof S.openCodeSearch === 'function') {
        S.openCodeSearch(prefill, { triggerEl });
      } else if (typeof window.ZL_OPEN_CODE_SEARCH === 'function') {
        window.ZL_OPEN_CODE_SEARCH(prefill, { triggerEl });
      } else if (typeof window.ZL_CODE_SEARCH?.open === 'function') {
        window.ZL_CODE_SEARCH.open(prefill, { triggerEl });
      }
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
            <button type="button" class="zl-back-btn" id="zl-home-board">Show on map →</button>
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
        note.innerHTML = 'Live Ask requires the local server (<code>lu floorplan serve</code>). Pick a view from the sidebar or explore the full map.';
        return;
      }
      if (!(SERVER && SERVER.cli && SERVER.engine)) {
        note.textContent = 'No AI CLI is currently available. Switch provider or install the CLI to ask live questions.';
        return;
      }
      cancelHomeAsk();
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
          <button type="button" class="zl-back-btn" id="zl-home-stop">Stop</button>
        </div>
        <div class="zl-home-answer-body"><p class="zl-mono" style="font-size:12px;color:var(--frappe-subtext0)">${h(q)}</p></div>
      `;
      document.getElementById('zl-home-stop')?.addEventListener('click', () => {
        cancelHomeAsk();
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
          if (!canAsk) note.innerHTML = 'Live Ask requires the local server (<code>lu floorplan serve</code>).';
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
