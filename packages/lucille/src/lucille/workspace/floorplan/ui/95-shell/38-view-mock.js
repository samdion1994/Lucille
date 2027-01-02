// lucille: Mock Tests view (#view=mock).
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;
  const {
    G,
    h,
    hk,
    projectName,
    ICONS,
    files,
    nodes,
    routes,
    datasets,
    screens,
    bindRowActivation,
    openInMap,
    hasCodeViewer,
    openCode,
    openMockOnMap,
  } = S;

  // ---------- Live Mock Runner Helpers & State ----------
  const mockState = {
    fetchSeq: 0,
    runSeq: 0,
    suites: [],
    toolchainReady: false,
    toolchainNote: '',
    loadingSuites: false,
    suitesError: '',
    runningCut: '',
    runResult: null,
    runError: '',
    generatingProg: '',
    genStatus: '',
    progQuery: '',
    showAllProgs: false,
    expandedCases: new Set(),
    showRawOutput: false,
  };

  function getLiveServer() {
    if (S.SC?.exported) return null;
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

  async function mockApiPost(path, body) {
    const srv = getLiveServer();
    if (!srv) throw new Error('Live Floorplan server is not available.');
    const headers = { 'Content-Type': 'application/json' };
    const token = getAuthToken(srv);
    if (token) headers['X-Floorplan-Token'] = token;
    const res = await fetch(path, {
      method: 'POST',
      headers,
      body: JSON.stringify(body || {}),
      cache: 'no-store',
    });
    let payload = {};
    if (typeof res.text === 'function') {
      const txt = await res.text();
      if (txt) {
        try { payload = JSON.parse(txt); } catch { payload = { error: txt }; }
      }
    } else if (typeof res.json === 'function') {
      payload = await res.json();
    }
    if (!res.ok) {
      throw new Error(payload?.error || `Request failed (${res.status})`);
    }
    return payload;
  }

  function buildTargetCardHtml(target, isLiveRunner) {
    if (!target) return '';
    const arg = S.shellArg(target.path);
    const cliList = [
      { label: 'Inspect dependencies', cmd: `lu mock deps ${arg}` },
      { label: 'Initialize suite', cmd: `lu mock init ${arg}` },
      { label: 'Run mock tests', cmd: 'lu mock run' },
    ];
    const boundaryBadge = [target.boundary, target.target].filter(Boolean).join(' · ');
    return `
      <section class="zl-mock-target-card" id="zl-mock-target-card" aria-label="Selected from Code Viewer">
        <div class="zl-mock-target-hdr">
          <div>
            <span class="zl-mock-target-kicker">Selected from Code Viewer</span>
            <h2 class="zl-mock-target-title">
              <span class="zl-mono">${h(target.name || target.path.split('/').pop() || target.path)}</span>
              ${target.line > 0 ? `<span class="zl-badge blue">L${h(String(target.line))}</span>` : ''}
              ${boundaryBadge ? `<span class="zl-badge peach">${h(boundaryBadge)}</span>` : ''}
            </h2>
            <div class="zl-mock-target-path">${h(target.path)}</div>
          </div>
          <button type="button" class="zl-mock-target-dismiss" id="zl-mock-target-dismiss" aria-label="Clear selected program" title="Dismiss selection">Dismiss</button>
        </div>
        <div class="zl-mock-cli-list">
          ${cliList.map((c) => `
            <div class="zl-mock-cli-row">
              <code title="${hk(c.label)}">${h(c.cmd)}</code>
              <button type="button" class="zl-copy-btn" data-cmd="${hk(c.cmd)}" title="Copy ${hk(c.label)} command">Copy CLI</button>
            </div>
          `).join('')}
        </div>
        <div class="zl-mock-target-actions">
          ${isLiveRunner ? `
            <button type="button" class="zl-mock-primary-btn" id="zl-mock-target-gen" data-mock-gen-prog="${hk(target.path)}">
              ${ICONS.flask}
              <span>Create Test</span>
            </button>
          ` : ''}
          <button type="button" class="${isLiveRunner ? 'zl-back-btn' : 'zl-mock-primary-btn'}" id="zl-mock-open-map">
            ${ICONS.map}
            <span>Open on Map to run interactively</span>
          </button>
          <button type="button" class="zl-back-btn" id="zl-mock-view-source">
            ${ICONS.code}
            <span>View source${target.line > 0 ? ` (L${h(String(target.line))})` : ''}</span>
          </button>
        </div>
      </section>
    `;
  }

  function renderRunResultsHtml() {
    if (mockState.runningCut) {
      return `
        <div class="zl-mock-results-state" role="status" aria-live="polite">
          <span class="zl-mock-spinner" aria-hidden="true"></span>
          <div>
            <div class="zl-mock-results-title">Running tests…</div>
            <div class="zl-mono zl-cell-muted">${h(mockState.runningCut)}</div>
          </div>
        </div>
      `;
    }
    if (mockState.runError) {
      return `
        <div class="zl-mock-error-box" role="alert">
          <strong>Test run failed</strong>
          <p>${h(mockState.runError)}</p>
        </div>
      `;
    }
    const res = mockState.runResult;
    if (!res) {
      return `
        <div class="zl-mock-results-empty">
          <div class="zl-mock-empty-ico">${ICONS.flask}</div>
          <h3>No results yet</h3>
          <p>Select a test suite on the left and click <strong>Run</strong> to execute it and inspect results.</p>
        </div>
      `;
    }

    const cases = Array.isArray(res.cases) ? res.cases : [];
    const passed = Number.isFinite(Number(res.passed))
      ? Number(res.passed)
      : cases.filter((c) => c.status === 'passed').length;
    const failed = Number.isFinite(Number(res.failed))
      ? Number(res.failed)
      : cases.filter((c) => c.status !== 'passed').length;
    const overallOk = Boolean(res.ok && failed === 0);

    const casesHtml = cases.length
      ? `<div class="zl-mock-cases-list">
          ${cases.map((tc, idx) => {
            const st = String(tc.status || 'failed').toLowerCase();
            const isPass = st === 'passed';
            const badgeCls = isPass ? 'green' : (st === 'error' ? 'peach' : 'red');
            const statusLabel = isPass ? 'Pass' : (st === 'error' ? 'Error' : 'Fail');
            const expanded = mockState.expandedCases.has(idx);
            const assertions = Array.isArray(tc.assertions) ? tc.assertions : [];
            const durText = typeof tc.durationMs === 'number' && !Number.isNaN(tc.durationMs)
              ? `${Math.round(tc.durationMs)} ms`
              : '';
            const assertTable = assertions.length
              ? `<div class="zl-mock-assert-wrap">
                  <table class="zl-mock-assert-table">
                    <thead>
                      <tr>
                        <th>Field</th>
                        <th>Expected</th>
                        <th>Actual</th>
                        <th>Status</th>
                      </tr>
                    </thead>
                    <tbody>
                      ${assertions.map((a) => `
                        <tr class="${a.passed ? 'is-pass' : 'is-fail'}">
                          <td class="zl-mono">${h(a.label || '—')}</td>
                          <td class="zl-mono zl-mock-val-exp">${h(a.expected ?? '—')}</td>
                          <td class="zl-mono zl-mock-val-act">${h(a.actual ?? '—')}</td>
                          <td><span class="zl-badge ${a.passed ? 'green' : 'red'}">${a.passed ? 'PASS' : 'FAIL'}</span></td>
                        </tr>
                      `).join('')}
                    </tbody>
                  </table>
                </div>`
              : '<div class="zl-mock-case-empty">No individual assertions reported for this test case.</div>';
            return `
              <div class="zl-mock-case-item is-${hk(st)}">
                <button type="button" class="zl-mock-case-hdr" data-mock-case-toggle="${idx}" aria-expanded="${expanded ? 'true' : 'false'}">
                  <span class="zl-badge ${badgeCls}">${h(statusLabel)}</span>
                  <span class="zl-mono zl-mock-case-name">${h(tc.name || `Case ${idx + 1}`)}</span>
                  <span class="zl-mock-case-meta">
                    ${assertions.length ? `<span>${assertions.length} ${assertions.length === 1 ? 'check' : 'checks'}</span>` : ''}
                    ${durText ? `<span>${h(durText)}</span>` : ''}
                    <span class="zl-mock-case-chev">${expanded ? '▴' : '▾'}</span>
                  </span>
                </button>
                <div class="zl-mock-case-body" ${expanded ? '' : 'hidden'}>
                  ${tc.error ? `<div class="zl-mock-case-err">${h(tc.error)}</div>` : ''}
                  ${assertTable}
                </div>
              </div>
            `;
          }).join('')}
        </div>`
      : '<div class="zl-mock-case-empty">No test cases returned by runner.</div>';

    const hasFooter = Boolean(res.command || res.output);

    return `
      <div class="zl-mock-res-hdr">
        <div>
          <div class="zl-mock-res-title-row">
            <span class="zl-badge ${overallOk ? 'green' : 'red'}">${overallOk ? 'Passed' : 'Failed'}</span>
            <span class="zl-mono zl-mock-res-file">${h(res.cutFile || '')}</span>
          </div>
          <div class="zl-mock-res-summary">
            <span class="zl-mock-pill-pass">${passed} passed</span>
            <span class="zl-mock-stat-sep" aria-hidden="true">·</span>
            <span class="zl-mock-pill-fail">${failed} failed</span>
          </div>
        </div>
        <div class="zl-mock-res-actions">
          ${res.program ? `<button type="button" class="zl-back-btn" data-mock-code="${hk(res.program)}" data-mock-label="${hk(res.program.split('/').pop() || res.program)}" title="View ${hk(res.program)}">${ICONS.code}<span>Program</span></button>` : ''}
          ${res.cutFile ? `<button type="button" class="zl-back-btn" data-mock-code="${hk(res.cutFile)}" data-mock-label="${hk(res.cutFile.split('/').pop() || res.cutFile)}" title="View ${hk(res.cutFile)}">${ICONS.code}<span>.cut</span></button>` : ''}
        </div>
      </div>
      ${res.error ? `<div class="zl-mock-error-box" role="alert"><strong>Runner error:</strong> ${h(res.error)}</div>` : ''}
      ${casesHtml}
      ${hasFooter ? `
        <div class="zl-mock-raw-wrap">
          <div class="zl-mock-res-footer">
            ${res.command ? `<button type="button" class="zl-copy-btn" data-cmd="${hk(res.command)}" title="Copy CLI command">Copy command</button>` : ''}
            ${res.output ? `<button type="button" class="zl-back-btn zl-mock-raw-toggle" id="zl-mock-raw-toggle" aria-expanded="${mockState.showRawOutput ? 'true' : 'false'}">${mockState.showRawOutput ? 'Hide raw output' : 'Raw output'}</button>` : ''}
          </div>
          ${res.output ? `<pre class="zl-mock-raw-output" id="zl-mock-raw-output" ${mockState.showRawOutput ? '' : 'hidden'}>${h(res.output)}</pre>` : ''}
        </div>
      ` : ''}
    `;
  }

  // ---------- View: Mock Tests ----------
  function renderMock() {
    const main = S.main;
    if (!main) return;
    const cvEnabled = hasCodeViewer();
    const isLiveServer = Boolean(getLiveServer());
    const liveRunnerActive = cvEnabled && isLiveServer;

    const cobolProgs = files.filter((f) => ((f.l || f.k || '').toLowerCase() === 'cobol' || /\.(cbl|cob)$/i.test(f.p || '')) && f.kind !== 'copybook');
    const target = cvEnabled && window._zlMockTarget && window._zlMockTarget.path ? window._zlMockTarget : null;
    const targetCardHtml = buildTargetCardHtml(target, liveRunnerActive);

    if (!liveRunnerActive) {
      let sampleProgs = cobolProgs.slice(0, 5);
      if (target) {
        const matchedProg = cobolProgs.find((f) => f.p === target.path);
        if (matchedProg && !sampleProgs.some((f) => f.p === target.path)) {
          sampleProgs = [matchedProg, ...cobolProgs.filter((f) => f.p !== target.path).slice(0, 4)];
        }
      }
      const hasCics = routes.length > 0 || screens.length > 0;
      const hasDb2 = nodes.some((n) => n.id?.startsWith('ext.db2.')) || (G.devres || []).some((r) => r.kind === 'db2_table');
      const hasIms = nodes.some((n) => n.id?.startsWith('ext.ims.')) || (G.devres || []).some((r) => r.kind === 'ims_segment');
      const hasData = datasets.length > 0;
      const boundaries = ['CALL', hasCics && 'CICS', hasDb2 && 'DB2 SQL', hasIms && 'IMS', hasData && 'VSAM / Datasets'].filter(Boolean);

      main.innerHTML = `
        <div class="zl-page">
          <header class="zl-page-hdr">
            <div>
              <h1>Mock Tests</h1>
              <p>COBOL unit tests with mocked boundaries across ${h(projectName)}</p>
            </div>
          </header>
          ${targetCardHtml}
          <div class="zl-teaser-box">
            <span class="zl-teaser-pill">Coming soon in UI · CLI ready</span>
            <h2>Automated .cut mock test suites</h2>
            <p>
              Generate, inspect, and run isolated COBOL unit tests with mocked CALL, CICS, SQL, and dataset
              boundaries directly from Floorplan.
            </p>
            <div class="zl-teaser-stats">
              <span class="zl-badge blue">${cobolProgs.length} COBOL ${cobolProgs.length === 1 ? 'program' : 'programs'} eligible</span>
              ${boundaries.map((b) => `<span class="zl-badge muted">${h(b)}</span>`).join('')}
            </div>
            ${sampleProgs.length ? `
              <div class="zl-teaser-preview">
                <div class="zl-table-scroll zl-table-compact">
                  <div class="zl-table-hdr">
                    <div class="zl-col-3">Program</div>
                    <div class="zl-col-2">Suite</div>
                    <div class="zl-col-5">Description</div>
                    <div class="zl-col-2 zl-right">${cvEnabled ? 'CLI / Source' : 'CLI / Map'}</div>
                  </div>
                  <div class="zl-table-body">
                    ${sampleProgs.map((f) => {
                      const isSelected = Boolean(target && f.p === target.path);
                      return `
                      <div class="zl-row zl-mock-row${isSelected ? ' zl-mock-row-selected' : ''}" tabindex="0" role="button" data-path="${hk(f.p)}" title="Click to open ${hk(f.name || f.p)} in map">
                        <div class="zl-col-3 zl-mono zl-cell-title zl-trunc" title="${hk(f.p)}">${h(f.name || f.p)}${isSelected ? ' <span class="zl-badge">Selected</span>' : ''}</div>
                        <div class="zl-col-2"><span class="zl-badge">.cut suite</span></div>
                        <div class="zl-col-5 zl-cell-muted zl-trunc" title="${hk(f.d || 'Mocked boundaries preview')}">${h(f.d || 'Mocked boundaries preview')}</div>
                        <div class="zl-col-2 zl-right"${cvEnabled ? ' style="display:flex;align-items:center;justify-content:flex-end;gap:6px;"' : ''}><button type="button" class="zl-copy-btn" data-stop-row data-cmd="${hk('lu mock generate ' + S.shellArg(f.p))}" title="Copy CLI command">Copy CLI</button>${cvEnabled ? `<button type="button" class="zl-inline-code-btn" data-stop-row data-mock-code="${hk(f.p)}" data-mock-label="${hk(f.name || f.p)}" title="View source of ${hk(f.p)}" aria-label="View source of ${hk(f.name || f.p)}">${ICONS.code}</button>` : ''}</div>
                      </div>`;
                    }).join('')}
                  </div>
                </div>
              </div>
            ` : ''}
          </div>
        </div>
      `;
      bindCommonMockHandlers(main, target);
      return;
    }

    // ---------- Live Interactive Unit Tests Workspace ----------
    const paintRunner = () => {
      const suites = mockState.suites || [];
      const sortedSuites = target
        ? [...suites].sort((a, b) => (a.program === target.path ? -1 : b.program === target.path ? 1 : 0))
        : suites;

      const coveredPaths = new Set();
      const coveredNames = new Set();
      for (const st of suites) {
        if (st.program) coveredPaths.add(String(st.program));
        if (st.programName) coveredNames.add(String(st.programName).toUpperCase());
      }
      const isProgCovered = (f) => {
        if (coveredPaths.has(f.p)) return true;
        const nm = String(f.name || '').toUpperCase();
        if (nm && coveredNames.has(nm)) return true;
        const stem = String(f.p || '').split('/').pop().replace(/\.[^.]+$/, '').toUpperCase();
        return Boolean(stem && coveredNames.has(stem));
      };
      const uncoveredProgs = cobolProgs.filter((f) => !isProgCovered(f));
      const coveredCount = cobolProgs.length - uncoveredProgs.length;
      const baseProgs = mockState.showAllProgs ? cobolProgs : uncoveredProgs;

      const q = mockState.progQuery.trim().toLowerCase();
      const filteredProgs = baseProgs.filter((f) => {
        if (!q) return true;
        return String(f.name || '').toLowerCase().includes(q)
          || String(f.p || '').toLowerCase().includes(q)
          || String(f.d || '').toLowerCase().includes(q);
      });

      const toolchainStateCls = mockState.loadingSuites
        ? 'is-checking'
        : (mockState.toolchainReady ? 'is-ready' : 'is-missing');
      const toolchainLabel = mockState.loadingSuites
        ? 'Checking toolchain…'
        : (mockState.toolchainReady ? 'Ready to run' : (mockState.toolchainNote || 'Install GnuCOBOL to run tests'));

      const progSecTitle = mockState.showAllProgs
        ? `All Programs (${filteredProgs.length})`
        : `Programs Without Tests (${filteredProgs.length})`;

      main.innerHTML = `
        <div class="zl-page" id="zl-mock-runner">
          <header class="zl-page-hdr">
            <div>
              <h1>Unit Tests</h1>
              <p>Run and create COBOL unit tests across ${h(projectName)}</p>
            </div>
          </header>
          ${targetCardHtml}
          <div class="zl-mock-runner-bar" role="region" aria-label="Unit test status">
            <div class="zl-mock-runner-stats">
              <span class="zl-mock-stat-text">${suites.length} ${suites.length === 1 ? 'test suite' : 'test suites'}</span>
              <span class="zl-mock-stat-sep" aria-hidden="true">·</span>
              <span class="zl-mock-stat-text">${cobolProgs.length} ${cobolProgs.length === 1 ? 'program' : 'programs'}</span>
              <span class="zl-mock-stat-sep" aria-hidden="true">·</span>
              <span class="zl-mock-toolchain-status ${toolchainStateCls}" id="zl-mock-toolchain-badge" title="${hk(mockState.toolchainNote || toolchainLabel)}">${h(toolchainLabel)}</span>
            </div>
            <button type="button" class="zl-back-btn" id="zl-mock-refresh-btn" ${mockState.loadingSuites ? 'disabled' : ''}>
              ${ICONS.refresh}
              <span>${mockState.loadingSuites ? 'Refreshing…' : 'Refresh'}</span>
            </button>
          </div>
          ${mockState.genStatus ? `<div class="zl-mock-notice" role="status">${h(mockState.genStatus)}</div>` : ''}
          <div class="zl-mock-runner-grid">
            <div class="zl-mock-runner-left">
              <section class="zl-mock-card" aria-label="Test suites">
                <div class="zl-mock-card-hdr">
                  <h2>Test Suites (${suites.length})</h2>
                </div>
                ${mockState.suitesError ? `<div class="zl-mock-error-box" role="alert">${h(mockState.suitesError)}</div>` : ''}
                ${mockState.loadingSuites && !suites.length
                  ? '<div class="zl-mock-empty-note">Scanning for .cut test suites…</div>'
                  : (sortedSuites.length
                    ? `<div class="zl-mock-suites-list">
                        ${sortedSuites.map((st) => {
                          const isTargetSuite = Boolean(target && st.program === target.path);
                          const isRunning = mockState.runningCut === st.cutFile;
                          const isActiveRes = mockState.runResult && mockState.runResult.cutFile === st.cutFile;
                          const bList = Array.isArray(st.boundaries) ? st.boundaries : [];
                          const tcCount = Number(st.testCases) || 0;
                          return `
                            <div class="zl-mock-suite-card${isTargetSuite ? ' is-selected' : ''}${isActiveRes ? ' is-active' : ''}" tabindex="0">
                              <div class="zl-mock-suite-top">
                                <div class="zl-mock-suite-id">
                                  <div class="zl-mono zl-mock-suite-name">${h(st.suiteName || st.cutFile.split('/').pop() || st.cutFile)}</div>
                                  <div class="zl-mono zl-mock-suite-path" title="${hk(st.cutFile)}">${h(st.cutFile)}</div>
                                </div>
                                <div class="zl-mock-suite-btns">
                                  <button type="button" class="zl-mock-primary-btn zl-mock-run-btn" data-mock-run-cut="${hk(st.cutFile)}" data-mock-run-prog="${hk(st.program || '')}" ${mockState.runningCut ? 'disabled' : ''}>
                                    <span>${isRunning ? 'Running…' : 'Run'}</span>
                                  </button>
                                  <button type="button" class="zl-inline-code-btn" data-mock-code="${hk(st.cutFile)}" data-mock-label="${hk(st.suiteName || st.cutFile)}" title="View ${hk(st.cutFile)}" aria-label="View source of ${hk(st.cutFile)}">${ICONS.code}</button>
                                </div>
                              </div>
                              <div class="zl-mock-suite-meta">
                                <span class="zl-badge blue">${tcCount} ${tcCount === 1 ? 'test' : 'tests'}</span>
                                ${bList.map((b) => `<span class="zl-badge peach">${h(b)}</span>`).join('')}
                              </div>
                            </div>
                          `;
                        }).join('')}
                      </div>`
                    : '<div class="zl-mock-empty-note">No test suites yet. Create one from a program below.</div>')}
              </section>

              <section class="zl-mock-card" aria-label="Programs without tests">
                <div class="zl-mock-card-hdr">
                  <h2>${h(progSecTitle)}</h2>
                  <div class="zl-mock-prog-hdr-tools">
                    ${coveredCount > 0 ? `<button type="button" class="zl-mock-link-btn" id="zl-mock-toggle-all-progs">${mockState.showAllProgs ? 'Untested only' : `Show all ${cobolProgs.length}`}</button>` : ''}
                    ${(baseProgs.length > 5 || mockState.progQuery) ? `<input type="search" id="zl-mock-prog-filter" class="zl-mock-filter-input" placeholder="Filter…" value="${hk(mockState.progQuery)}" aria-label="Filter COBOL programs">` : ''}
                  </div>
                </div>
                ${filteredProgs.length
                  ? `<div class="zl-mock-programs-list">
                      ${filteredProgs.slice(0, 20).map((f) => {
                        const isSel = Boolean(target && f.p === target.path);
                        const isGen = mockState.generatingProg === f.p;
                        const rowTip = f.d ? `${f.p} — ${f.d}` : f.p;
                        return `
                          <div class="zl-mock-prog-row${isSel ? ' zl-mock-row-selected' : ''}" tabindex="0">
                            <span class="zl-mono zl-mock-prog-name zl-trunc" title="${hk(rowTip)}">${h(f.name || f.p)}</span>
                            <div class="zl-mock-prog-actions">
                              <button type="button" class="zl-back-btn zl-mock-gen-btn" data-mock-gen-prog="${hk(f.p)}" ${mockState.generatingProg ? 'disabled' : ''}>
                                <span>${isGen ? 'Creating…' : 'Create Test'}</span>
                              </button>
                              <button type="button" class="zl-inline-code-btn" data-mock-code="${hk(f.p)}" data-mock-label="${hk(f.name || f.p)}" title="View source of ${hk(f.p)}" aria-label="View source of ${hk(f.p)}">${ICONS.code}</button>
                            </div>
                          </div>
                        `;
                      }).join('')}
                    </div>`
                  : `<div class="zl-mock-empty-note">${q ? 'No programs match this filter.' : (coveredCount > 0 ? 'Every COBOL program already has a test suite.' : 'No COBOL programs found.')}</div>`}
              </section>
            </div>

            <section class="zl-mock-runner-right zl-mock-card" id="zl-mock-results-panel" aria-label="Test results">
              <div class="zl-mock-card-hdr">
                <h2>Test Results</h2>
              </div>
              ${renderRunResultsHtml()}
            </section>
          </div>
        </div>
      `;

      bindCommonMockHandlers(main, target);
      bindRunnerHandlers();
    };

    const loadSuites = async () => {
      const seq = ++mockState.fetchSeq;
      mockState.loadingSuites = true;
      mockState.suitesError = '';
      paintRunner();
      try {
        const data = await mockApiPost('/api/mock/suites', {});
        if (seq !== mockState.fetchSeq) return;
        mockState.suites = Array.isArray(data?.suites) ? data.suites : [];
        mockState.toolchainReady = Boolean(data?.toolchainReady);
        mockState.toolchainNote = String(data?.toolchainNote || '');
      } catch (err) {
        if (seq !== mockState.fetchSeq) return;
        mockState.suitesError = err?.message || 'Failed to discover .cut suites.';
      } finally {
        if (seq === mockState.fetchSeq) {
          mockState.loadingSuites = false;
          paintRunner();
        }
      }
    };

    const runSuite = async (cutFile, program) => {
      if (!cutFile) return;
      const seq = ++mockState.runSeq;
      mockState.runningCut = cutFile;
      mockState.runError = '';
      mockState.showRawOutput = false;
      paintRunner();
      try {
        const body = program ? { cutFile, program } : { cutFile };
        const data = await mockApiPost('/api/mock/run', body);
        if (seq !== mockState.runSeq) return;
        mockState.runResult = data;
        mockState.expandedCases = new Set();
        const cases = Array.isArray(data?.cases) ? data.cases : [];
        cases.forEach((tc, idx) => {
          if (String(tc.status || '').toLowerCase() !== 'passed') {
            mockState.expandedCases.add(idx);
          }
        });
      } catch (err) {
        if (seq !== mockState.runSeq) return;
        mockState.runResult = null;
        mockState.runError = err?.message || 'Test suite execution failed.';
      } finally {
        if (seq === mockState.runSeq) {
          mockState.runningCut = '';
          paintRunner();
        }
      }
    };

    const generateSuite = async (progPath) => {
      if (!progPath) return;
      mockState.generatingProg = progPath;
      mockState.genStatus = `Creating test suite for ${progPath}…`;
      paintRunner();
      try {
        const res = await mockApiPost('/api/mock/generate', {
          program: progPath,
          real: [],
          scenarios: 'all',
          force: false,
        });
        const generatedFile = res?.file || res?.cutFile || '';
        mockState.genStatus = generatedFile
          ? `Created ${generatedFile}`
          : `Created test suite for ${progPath}`;
        mockState.generatingProg = '';
        await loadSuites();
      } catch (err) {
        mockState.generatingProg = '';
        mockState.genStatus = `Could not create test: ${err?.message || 'Unknown error'}`;
        paintRunner();
      }
    };

    const bindRunnerHandlers = () => {
      document.getElementById('zl-mock-refresh-btn')?.addEventListener('click', () => {
        loadSuites();
      });
      document.getElementById('zl-mock-toggle-all-progs')?.addEventListener('click', () => {
        mockState.showAllProgs = !mockState.showAllProgs;
        paintRunner();
      });
      const filterEl = document.getElementById('zl-mock-prog-filter');
      if (filterEl) {
        filterEl.addEventListener('input', () => {
          mockState.progQuery = filterEl.value;
          paintRunner();
          const nextInput = document.getElementById('zl-mock-prog-filter');
          if (nextInput) {
            nextInput.focus();
            nextInput.setSelectionRange?.(nextInput.value.length, nextInput.value.length);
          }
        });
      }
      main.querySelectorAll('[data-mock-run-cut]').forEach((btn) => {
        btn.addEventListener('click', () => {
          runSuite(btn.dataset.mockRunCut, btn.dataset.mockRunProg || '');
        });
      });
      main.querySelectorAll('[data-mock-gen-prog]').forEach((btn) => {
        btn.addEventListener('click', () => {
          generateSuite(btn.dataset.mockGenProg);
        });
      });
      main.querySelectorAll('[data-mock-case-toggle]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const idx = Number(btn.dataset.mockCaseToggle);
          if (!Number.isFinite(idx)) return;
          if (mockState.expandedCases.has(idx)) mockState.expandedCases.delete(idx);
          else mockState.expandedCases.add(idx);
          paintRunner();
        });
      });
      document.getElementById('zl-mock-raw-toggle')?.addEventListener('click', () => {
        mockState.showRawOutput = !mockState.showRawOutput;
        paintRunner();
      });
      S.bindListKeyNav?.(main, {
        rowSelector: '.zl-mock-suite-card, .zl-mock-prog-row',
        onActivate: (el) => {
          const btn = el.querySelector('[data-mock-run-cut], [data-mock-gen-prog]');
          if (btn && !btn.disabled) btn.click();
        },
      });
    };

    loadSuites();
  }

  function bindCommonMockHandlers(main, target) {
    if (target) {
      document.getElementById('zl-mock-target-dismiss')?.addEventListener('click', () => {
        window._zlMockTarget = null;
        renderMock();
      });
      document.getElementById('zl-mock-open-map')?.addEventListener('click', () => {
        openMockOnMap(target.path, target);
      });
      document.getElementById('zl-mock-view-source')?.addEventListener('click', (ev) => {
        openCode(target.path, {
          line: target.line || 1,
          label: target.name || target.path,
          context: 'Mock Tests',
          triggerEl: ev.currentTarget,
        });
      });
    }
    const activateMockRow = (el) => {
      if (target && el.dataset.path === target.path) openMockOnMap(target.path, target);
      else openInMap('f:' + el.dataset.path);
    };
    bindRowActivation(main, '.zl-mock-row', activateMockRow);
    const mockTableBody = main.querySelector('.zl-teaser-preview .zl-table-body');
    if (mockTableBody) {
      S.bindListKeyNav?.(main, {
        rowSelector: '.zl-mock-row',
        onActivate: activateMockRow,
      });
    }
    main.querySelectorAll('[data-cmd]').forEach((b) => {
      b.addEventListener('click', (ev) => {
        ev.stopPropagation();
        S.copyText(b.dataset.cmd, b);
      });
    });
    main.querySelectorAll('[data-mock-code]').forEach((b) => {
      b.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        openCode(b.dataset.mockCode, { label: b.dataset.mockLabel || '', context: 'Mock Tests', triggerEl: b });
      });
    });
  }

  S.registerView('mock', renderMock);
})();
