// lucille: Mock Tests teaser view (#view=mock).
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;
  const {
    G,
    h,
    hk,
    projectName,
    files,
    nodes,
    routes,
    datasets,
    screens,
    bindRowActivation,
    openInMap,
  } = S;

  // ---------- View: Mock Tests (Coming Soon Teaser) ----------
  function renderMock() {
    const main = S.main;
    if (!main) return;
    const cobolProgs = files.filter((f) => ((f.l || f.k || '').toLowerCase() === 'cobol' || /\.(cbl|cob)$/i.test(f.p || '')) && f.kind !== 'copybook');
    const sampleProgs = cobolProgs.slice(0, 5);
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
                  <div class="zl-col-2 zl-right">CLI / Map</div>
                </div>
                <div class="zl-table-body">
                  ${sampleProgs.map((f) => `
                    <div class="zl-row zl-mock-row" tabindex="0" role="button" data-path="${hk(f.p)}" title="Click to open ${hk(f.name || f.p)} in map">
                      <div class="zl-col-3 zl-mono zl-cell-title zl-trunc" title="${hk(f.p)}">${h(f.name || f.p)}</div>
                      <div class="zl-col-2"><span class="zl-badge">.cut suite</span></div>
                      <div class="zl-col-5 zl-cell-muted zl-trunc" title="${hk(f.d || 'Mocked boundaries preview')}">${h(f.d || 'Mocked boundaries preview')}</div>
                      <div class="zl-col-2 zl-right"><button type="button" class="zl-copy-btn" data-stop-row data-cmd="${hk('lu mock generate ' + S.shellArg(f.p))}" title="Copy CLI command">Copy CLI</button></div>
                    </div>
                  `).join('')}
                </div>
              </div>
            </div>
          ` : ''}
        </div>
      </div>
    `;
    bindRowActivation(main, '.zl-mock-row', (el) => openInMap('f:' + el.dataset.path));
    main.querySelectorAll('[data-cmd]').forEach((b) => {
      b.addEventListener('click', (ev) => {
        ev.stopPropagation();
        S.copyText(b.dataset.cmd, b);
      });
    });
  }

  S.registerView('mock', renderMock);
})();
