// lucille: Stitch shell Resource Test Data generator view.
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;
  const {
    SC,
    h,
    hk,
    parseJsonResponse,
    openInMap,
  } = S;

  function buildBreadcrumb(items) {
    if (typeof S.renderBreadcrumb === 'function') return S.renderBreadcrumb(items);
    const nav = document.createElement('nav');
    nav.className = 'zl-breadcrumb';
    nav.setAttribute('aria-label', 'Breadcrumb');
    items.forEach((it, idx) => {
      if (idx > 0) {
        const sep = document.createElement('span');
        sep.className = 'zl-crumb-sep';
        sep.setAttribute('aria-hidden', 'true');
        sep.textContent = '/';
        nav.appendChild(sep);
      }
      if (typeof it.onClick === 'function' && idx < items.length - 1) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'zl-crumb-btn';
        btn.textContent = it.label;
        btn.addEventListener('click', it.onClick);
        nav.appendChild(btn);
      } else {
        const span = document.createElement('span');
        span.className = 'zl-crumb-cur';
        if (idx === items.length - 1) span.setAttribute('aria-current', 'page');
        span.textContent = it.label;
        nav.appendChild(span);
      }
    });
    return nav;
  }

  function renderResourceTestData(item, opts = {}) {
    const main = S.main;
    if (!main) return;
    const detailOpts = (opts && typeof opts === 'object') ? opts : {};
    const SERVER = S.SERVER;
    const d = item.dataset;
    const layouts = d?.layouts || [];
    let layIdx = 0, recIdx = 0, viewIdx = 0;
    let rows = 10, seed = '', fmt = 'csv', busy = false, out = null, reqSeq = 0;
    const canGenerate = !!(SERVER && SERVER.token && !SC.exported);
    const resKey = typeof S.resourceDetailKey === 'function'
      ? S.resourceDetailKey(item)
      : (item.id && item.id !== 'n:' ? item.id : `${item.type || 'RES'}:${item.name || d?.name || ''}`);
    S.setDetailRoute?.('resources', `testdata:${resKey}`, {
      key: `testdata:${resKey}`,
      skipPush: Boolean(detailOpts.skipPush),
      fromHash: Boolean(detailOpts.fromHash),
      label: `${item.name || d?.name || 'Resource'} · Test Data`,
      kind: 'Test Data',
      view: 'resources',
      detail: `testdata:${resKey}`,
      run: () => {
        S.setView?.('resources', { skipRender: true, skipPush: true });
        renderResourceTestData(item);
      },
    });
    main.scrollTop = 0;
    const host = document.createElement('div');
    main.innerHTML = '';
    main.appendChild(host);

    const goBackToResources = () => {
      reqSeq++;
      if (typeof S.clearDetailRoute === 'function') S.clearDetailRoute('resources');
      else if (S.views.resources) S.views.resources();
      else S.setView?.('resources');
    };

    function paint() {
      if (!host.isConnected) return;
      const l = layouts[layIdx] || layouts[0];
      const records = l?.records || [];
      const rec = records[recIdx] || records[0];
      const views = rec?.views || [];
      const v = views[viewIdx] || views[0];

      host.innerHTML = `
        <div class="zl-page">
          <div class="zl-detail-topbar">
            <div class="zl-detail-topbar-left">
              <button type="button" class="zl-back-btn" id="zl-resd-back" aria-label="Back to Resources" title="Back to Resources">←</button>
              <div id="zl-resd-crumb"></div>
            </div>
            <div class="zl-detail-actions-right"></div>
          </div>
          <header class="zl-page-hdr zl-detail-hdr">
            <div class="zl-detail-hdr-main">
              <div class="zl-detail-title-row">
                <h1>Generate Test Data — ${h(d.name)}</h1>
                <span class="zl-badge">${h(item.badge)}</span>
              </div>
              <p>${h(item.usage)} · ${layouts.length} ${layouts.length === 1 ? 'COBOL record layout' : 'COBOL record layouts'}</p>
              <div class="zl-detail-actions">
                <button type="button" class="zl-btn zl-btn-ghost" id="zl-resd-inspect">Inspect layout →</button>
                ${item.id && SC.exists(item.id) ? `<button type="button" class="zl-btn zl-btn-ghost" id="zl-resd-map">Map →</button>` : ''}
              </div>
            </div>
          </header>

          ${l && rec ? `
            <section class="zl-detail-sec" style="margin-top:18px;">
              <h2>Layout: ${h(rec.name)} (${h(rec.length || v?.length || 0)} bytes)</h2>
              ${layouts.length > 1 ? `<div class="zl-filter-bar" style="padding:0 0 10px;">${layouts.map((x, i) => `<button type="button" class="zl-filter-pill ${i === layIdx ? 'active' : ''}" aria-pressed="${i === layIdx ? 'true' : 'false'}" data-lidx="${i}">${h((x.source?.path || '').split('/').pop() || 'Layout ' + (i + 1))}</button>`).join('')}</div>` : ''}
              ${records.length > 1 ? `<div class="zl-filter-bar" style="padding:0 0 10px;">${records.map((rc, i) => `<button type="button" class="zl-filter-pill ${i === recIdx ? 'active' : ''}" aria-pressed="${i === recIdx ? 'true' : 'false'}" data-ridx="${i}">${h(rc.name || 'Record ' + (i + 1))}</button>`).join('')}</div>` : ''}
              ${views.length > 1 ? `<div class="zl-filter-bar" style="padding:0 0 10px;">${views.map((vw, i) => `<button type="button" class="zl-filter-pill ${i === viewIdx ? 'active' : ''}" aria-pressed="${i === viewIdx ? 'true' : 'false'}" data-vidx="${i}">${h(vw.redefines ? vw.name + ' REDEFINES ' + vw.redefines : 'As declared')}</button>`).join('')}</div>` : ''}

              <div class="zl-resd-controls">
                <label style="display:flex;flex-direction:column;gap:4px;font-size:12px;color:var(--frappe-subtext1);">
                  Rows
                  <input id="zl-resd-rows" type="number" min="1" max="10000" value="${hk(rows)}" style="width:90px;padding:6px 8px;border-radius:6px;border:1px solid var(--hair-2);background:var(--frappe-base);color:var(--frappe-text);font-family:var(--mono);font-size:12px;">
                </label>
                <label style="display:flex;flex-direction:column;gap:4px;font-size:12px;color:var(--frappe-subtext1);">
                  Seed
                  <input id="zl-resd-seed" type="text" placeholder="auto" value="${hk(seed)}" style="width:90px;padding:6px 8px;border-radius:6px;border:1px solid var(--hair-2);background:var(--frappe-base);color:var(--frappe-text);font-family:var(--mono);font-size:12px;">
                </label>
                <label style="display:flex;flex-direction:column;gap:4px;font-size:12px;color:var(--frappe-subtext1);">
                  Format
                  <select id="zl-resd-fmt" style="padding:6px 10px;border-radius:6px;border:1px solid var(--hair-2);background:var(--frappe-base);color:var(--frappe-text);font-family:var(--mono);font-size:12px;">
                    <option value="csv" ${fmt === 'csv' ? 'selected' : ''}>CSV (readable)</option>
                    <option value="records-ascii" ${fmt === 'records-ascii' ? 'selected' : ''}>Fixed-width ASCII</option>
                    <option value="records" ${fmt === 'records' ? 'selected' : ''}>EBCDIC binary (.bin)</option>
                    <option value="hex" ${fmt === 'hex' ? 'selected' : ''}>Hex dump</option>
                  </select>
                </label>
                <button type="button" class="zl-btn zl-btn-primary" id="zl-resd-gen" ${(!canGenerate || busy) ? 'disabled' : ''}>
                  ${busy ? 'Generating…' : 'Generate test data'}
                </button>
                ${out && !out.error ? `<button type="button" class="zl-btn zl-btn-ghost" id="zl-resd-dl">Download</button>` : ''}
              </div>

              ${!canGenerate ? `<p style="font-size:12.5px;color:var(--frappe-subtext0);">Live generation requires <code>lu floorplan serve</code>. CLI equivalent: <code>lu testdata --rows ${h(rows)}</code></p>` : ''}
              ${out?.error ? `<p style="font-size:13px;color:var(--frappe-red);">${h(out.error)}</p>` : ''}
              ${out && out.text != null ? `<pre class="zl-code-block">${h(out.text)}</pre>` : ''}
              ${out && out.base64 ? `<p style="font-size:13px;color:var(--frappe-green);">Generated ${h(out.rows ?? rows)} EBCDIC records (${h(out.bytes ?? '?')} bytes). Click <strong>Download</strong> to save <code>.bin</code>.</p>` : ''}
            </section>
          ` : ''}
        </div>
      `;

      const crumbSlot = host.querySelector('#zl-resd-crumb');
      if (crumbSlot) {
        crumbSlot.replaceWith(buildBreadcrumb([
          { label: 'Resources', onClick: goBackToResources },
          { label: item.name || d?.name || 'Resource', onClick: () => { reqSeq++; S.renderResourceDetail?.(item); } },
          { label: 'Test Data' },
        ]));
      }

      document.getElementById('zl-resd-back')?.addEventListener('click', goBackToResources);
      const actionsRight = host.querySelector('.zl-detail-actions-right');
      if (actionsRight) {
        const copyBtn = S.renderCopyLinkButton?.({
          title: `Copy shareable link to ${item.name || d?.name || 'Resource'} test data`,
        });
        if (copyBtn) actionsRight.appendChild(copyBtn);
        else actionsRight.hidden = true;
      }
      document.getElementById('zl-resd-inspect')?.addEventListener('click', () => {
        reqSeq++;
        S.renderResourceDetail?.(item);
      });
      document.getElementById('zl-resd-map')?.addEventListener('click', () => {
        reqSeq++;
        openInMap(item.id);
      });
      host.querySelectorAll('[data-lidx]').forEach((b) => b.addEventListener('click', () => { reqSeq++; layIdx = +b.dataset.lidx; recIdx = 0; viewIdx = 0; busy = false; out = null; paint(); }));
      host.querySelectorAll('[data-ridx]').forEach((b) => b.addEventListener('click', () => { reqSeq++; recIdx = +b.dataset.ridx; viewIdx = 0; busy = false; out = null; paint(); }));
      host.querySelectorAll('[data-vidx]').forEach((b) => b.addEventListener('click', () => { reqSeq++; viewIdx = +b.dataset.vidx; busy = false; out = null; paint(); }));

      const syncInputs = () => {
        const rEl = document.getElementById('zl-resd-rows');
        const sEl = document.getElementById('zl-resd-seed');
        const fEl = document.getElementById('zl-resd-fmt');
        if (rEl) rows = Math.max(1, Math.min(10000, parseInt(rEl.value, 10) || 10));
        if (sEl) seed = sEl.value.trim();
        if (fEl) fmt = fEl.value;
      };

      document.getElementById('zl-resd-gen')?.addEventListener('click', async () => {
        syncInputs();
        let parsedSeed = null;
        if (seed !== '') {
          const n = Number(seed);
          if (!Number.isFinite(n) || !Number.isInteger(n)) {
            out = { error: 'Seed must be a whole number (or leave blank for auto).' };
            paint();
            return;
          }
          parsedSeed = n;
        }
        const ascii = fmt === 'records-ascii';
        const body = {
          dataset: d.name,
          program: l.program,
          fd: l.fd,
          record: rec.name,
          view: v?.redefines ? v.name : null,
          rows,
          seed: parsedSeed,
          format: ascii ? 'records' : fmt,
          charset: ascii ? 'ascii' : 'ebcdic',
        };
        const myReq = ++reqSeq;
        const mySel = { layIdx, recIdx, viewIdx };
        busy = true; out = null; paint();
        let nextOut;
        try {
          const resp = await fetch('/api/mockdata', {
            method: 'POST',
            headers: { 'content-type': 'application/json', 'x-floorplan-token': SERVER.token },
            body: JSON.stringify(body),
          });
          const { ok, status, data: res } = await parseJsonResponse(resp);
          nextOut = ok && res && (res.text != null || res.base64)
            ? res
            : { error: (res && res.error) || (!ok ? `Generating failed (HTTP ${status}).` : 'Generating failed.') };
        } catch {
          nextOut = { error: 'Could not reach the map server.' };
        }
        if (!host.isConnected || myReq !== reqSeq || mySel.layIdx !== layIdx || mySel.recIdx !== recIdx || mySel.viewIdx !== viewIdx) {
          return;
        }
        out = nextOut;
        busy = false;
        paint();
      });

      document.getElementById('zl-resd-dl')?.addEventListener('click', () => {
        if (!out) return;
        const rawBase = `${d.name || 'dataset'}.${rec.name || 'records'}`;
        const base = rawBase.replace(/[^A-Za-z0-9_.-]+/g, '-').replace(/^-+|-+$/g, '') || 'records';
        let blob, name;
        if (out.base64) {
          const raw = atob(out.base64), bytes = new Uint8Array(raw.length);
          for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
          blob = new Blob([bytes], { type: 'application/octet-stream' }); name = base + '.bin';
        } else {
          blob = new Blob([out.text], { type: fmt === 'csv' ? 'text/csv' : 'text/plain' });
          name = base + (fmt === 'csv' ? '.csv' : '.txt');
        }
        const downloadBlob = window.ZL_UTIL?.downloadBlob;
        if (typeof downloadBlob === 'function') {
          downloadBlob(blob, name);
        } else {
          const a = document.createElement('a');
          a.href = URL.createObjectURL(blob); a.download = name;
          document.body.appendChild(a); a.click(); a.remove();
          setTimeout(() => URL.revokeObjectURL(a.href), 4000);
        }
      });
    }

    paint();
  }

  S.renderResourceTestData = renderResourceTestData;
})();
