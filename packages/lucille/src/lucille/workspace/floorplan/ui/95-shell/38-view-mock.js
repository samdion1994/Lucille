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

  // ---------- View: Mock Tests ----------
  function renderMock() {
    const main = S.main;
    if (!main) return;
    const cvEnabled = hasCodeViewer();
    const cobolProgs = files.filter((f) => ((f.l || f.k || '').toLowerCase() === 'cobol' || /\.(cbl|cob)$/i.test(f.p || '')) && f.kind !== 'copybook');
    const target = cvEnabled && window._zlMockTarget && window._zlMockTarget.path ? window._zlMockTarget : null;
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

    const targetCardHtml = target ? (() => {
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
            <button type="button" class="zl-mock-primary-btn" id="zl-mock-open-map">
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
    })() : '';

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
    bindRowActivation(main, '.zl-mock-row', (el) => {
      if (target && el.dataset.path === target.path) openMockOnMap(target.path, target);
      else openInMap('f:' + el.dataset.path);
    });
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
