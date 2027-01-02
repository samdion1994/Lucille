// lucille: Stitch shell Resources view and Resource Detail.
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;
  const {
    SC,
    h,
    hk,
    PAGE_SIZE,
    ICONS,
    files,
    links,
    resourceItems,
    searchBoxHtml,
    bindSearchBox,
    updateSortHeaders,
    bindRowActivation,
    copyText,
    openInMap,
    hasCodeViewer,
    openCode,
    highlightInlineCode,
    resourceSourceInfo,
  } = S;

  // ---------- View: Resources & Resource Detail ----------
  const resourcesState = { activeType: 'all', query: '', page: 1, sortKey: null, sortDir: 'asc' };

  const FIELD_CAT_COLOR = {
    alphanumeric: '#8caaee',
    alphabetic: '#8caaee',
    numeric: '#a6d189',
    numeric_edited: '#81c8be',
    alphanumeric_edited: '#99d1db',
    national: '#ca9ee6',
    dbcs: '#ca9ee6',
    pointer: '#ef9f76',
    index: '#ef9f76',
    float: '#e78284',
    boolean: '#e5c890',
  };
  function fieldColor(f) {
    if (f.filler) return '#737994';
    if (f.use && /COMP|BINARY|PACKED/i.test(f.use)) return /3|PACKED/i.test(f.use) ? '#f4b8e4' : '#ef9f76';
    return FIELD_CAT_COLOR[f.cat] || '#babbf1';
  }

  function resourceDetailKey(item) {
    if (!item) return '';
    if (item.id && item.id !== 'n:') return item.id;
    return `${item.type || 'RES'}:${item.name || ''}`;
  }

  function findResourceByKey(key) {
    const raw = String(key || '').trim();
    if (!raw) return null;
    const all = resourceItems();
    return all.find((x) => resourceDetailKey(x) === raw)
      || all.find((x) => x.id === raw)
      || all.find((x) => x.name === raw)
      || all.find((x) => String(x.name || '').toUpperCase() === raw.toUpperCase())
      || null;
  }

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

  function renderResourceDetail(item, opts) {
    const main = S.main;
    if (!main) return;
    const detailOpts = (opts && typeof opts === 'object') ? opts : {};
    const resKey = resourceDetailKey(item);
    const resSrc = resourceSourceInfo(item);
    S.setDetailRoute?.('resources', resKey, {
      key: `res:${resKey}`,
      skipPush: Boolean(detailOpts.skipPush),
      replace: Boolean(detailOpts.replace),
      fromHash: Boolean(detailOpts.fromHash),
      label: item.name,
      kind: item.badge || 'Resource',
      sub: item.layout || '',
      view: 'resources',
      detail: resKey,
      codePath: resSrc?.path || '',
      codeLine: resSrc?.line || 1,
      run: () => {
        S.setView?.('resources', { skipRender: true, skipPush: true });
        renderResourceDetail(item);
      },
    });
    main.scrollTop = 0;
    const goBackToResources = () => {
      if (typeof S.clearDetailRoute === 'function') S.clearDetailRoute('resources');
      else renderResources();
    };
    const ds = item.dataset || null;
    const dev = item.devres || null;
    const schema = dev?.schema || null;
    const layouts = ds?.layouts || [];
    let layoutIdx = 0;
    let recIdx = 0;
    let viewIdx = 0;

    const psbPathByName = new Map();
    for (const f of files) {
      if (!f || !f.p) continue;
      const isPsb = f.kind === 'psb' || String(f.l || '').toUpperCase() === 'PSB' || /\.psb$/i.test(f.p);
      if (!isPsb) continue;
      const stem = String(f.name || f.p.split('/').pop().replace(/\.[^.]+$/, '')).toUpperCase();
      if (stem && !psbPathByName.has(stem)) psbPathByName.set(stem, f.p);
    }

    function draw() {
      const cvEnabled = hasCodeViewer();
      const resSrc = cvEnabled ? resourceSourceInfo(item, layoutIdx) : null;
      let bodyHtml = '';
      if (layouts.length) {
        const l = layouts[layoutIdx] || layouts[0];
        const copyPath = l.source?.path || '';
        const records = l.records || [];
        const rec = records[recIdx] || records[0];
        const v = rec?.views?.[viewIdx] || rec?.views?.[0];
        const fields = v?.fields || [];
        const recLen = rec?.length || v?.length || 0;
        const total = Math.max(v?.length || recLen, 1);
        const byteBar = fields.length ? `
          <div class="zl-byte-bar">
            ${fields.map((f) => {
              const len = Math.max(1, f.len || 1);
              const tip = `${f.q || f.n || 'FILLER'} ${f.pic ? 'PIC ' + f.pic : ''} bytes ${(f.off ?? 0) + 1}–${(f.off ?? 0) + len}`;
              return `<span style="flex:${len} 0 0;background:${fieldColor(f)}" title="${hk(tip)}">${(len * 600 / total) > 36 ? h(f.n || 'FILLER') : ''}</span>`;
            }).join('')}
          </div>
          <div class="zl-byte-scale"><span>Byte 1</span><span>${h(v?.length || recLen)} bytes</span></div>
        ` : '';
        bodyHtml += `
          <div class="zl-detail-sec">
            <h2>Copybook Layout (${h((l.source?.path || '').split('/').pop() || rec?.name || 'Record')}${recLen ? ` · ${h(recLen)} bytes` : ''})</h2>
            ${layouts.length > 1 ? `<div class="zl-filter-bar" style="padding:0 0 12px;">${layouts.map((x, i) => `<button type="button" class="zl-filter-pill ${i === layoutIdx ? 'active' : ''}" aria-pressed="${i === layoutIdx ? 'true' : 'false'}" data-lidx="${i}">${h((x.source?.path || '').split('/').pop() || 'Layout ' + (i + 1))}</button>`).join('')}</div>` : ''}
            ${records.length > 1 ? `<div class="zl-filter-bar" style="padding:0 0 12px;">${records.map((r, i) => `<button type="button" class="zl-filter-pill ${i === recIdx ? 'active' : ''}" aria-pressed="${i === recIdx ? 'true' : 'false'}" data-ridx="${i}" title="${hk((r.length || 0) + ' bytes')}">01 ${h(r.name || 'Record ' + (i + 1))}</button>`).join('')}</div>` : ''}
            ${rec?.views?.length > 1 ? `<div class="zl-filter-bar" style="padding:0 0 12px;">${rec.views.map((vw, i) => `<button type="button" class="zl-filter-pill ${i === viewIdx ? 'active' : ''}" aria-pressed="${i === viewIdx ? 'true' : 'false'}" data-vidx="${i}">${h(vw.redefines ? vw.name + ' REDEFINES ' + vw.redefines : 'As declared')}</button>`).join('')}</div>` : ''}
            ${byteBar}
            <div class="zl-table-scroll zl-table-compact zl-detail-list">
              <div class="zl-table-hdr">
                <div class="zl-col-1">Off</div>
                <div class="zl-col-1">Len</div>
                <div class="zl-col-1">Lv</div>
                <div class="zl-col-5">Field Name</div>
                <div class="zl-col-4">PIC / Usage</div>
              </div>
              <div class="zl-table-body">
                ${fields.map((f) => {
                  const offNum = Number(f.off ?? 0);
                  const offTxt = Number.isFinite(offNum) ? offNum + 1 : (f.off ?? '—');
                  const fLabel = `${h(f.n || 'FILLER')}${f.sub ? h(`(${f.sub.join(',')})`) : ''}`;
                  const canJump = Boolean(cvEnabled && copyPath && f.n && !f.filler);
                  const fieldCell = canJump
                    ? `<button type="button" class="zl-sym-btn" data-res-sym-path="${hk(copyPath)}" data-res-sym-query="${hk(f.n)}" data-res-sym-ctx="${hk(`Copybook field · ${f.n}`)}" data-res-embed="copybook" title="Find ${hk(f.n)} in ${hk(copyPath)}"><span class="zl-sw" style="background:${fieldColor(f)}"></span>${fLabel}</button>`
                    : `<span class="zl-sw" style="background:${fieldColor(f)}"></span>${fLabel}`;
                  return `
                  <div class="zl-row zl-row-static ${f.filler ? 'zl-filler' : ''}">
                    <div class="zl-col-1 zl-mono zl-cell-muted">${h(offTxt)}</div>
                    <div class="zl-col-1 zl-mono zl-cell-muted">${h(f.len ?? '—')}</div>
                    <div class="zl-col-1 zl-mono zl-cell-muted">${h(f.lv ?? '—')}</div>
                    <div class="zl-col-5 zl-mono zl-cell-title zl-trunc" title="${hk(f.q || f.n || 'FILLER')}">${fieldCell}</div>
                    <div class="zl-col-4 zl-mono zl-cell-muted zl-trunc">${h([f.pic ? 'PIC ' + f.pic : '', f.use || '', f.cat || ''].filter(Boolean).join(' · '))}</div>
                  </div>
                `;
                }).join('')}
              </div>
            </div>
            ${l.source?.text ? `<div class="zl-detail-sec"><div class="zl-code-hdr"><h2>Copybook Source (${h(l.source.path || '')})</h2><div class="zl-code-hdr-actions">${cvEnabled && l.source.path ? `<button type="button" class="zl-copy-btn" data-res-open-code="${hk(l.source.path)}" data-res-open-line="${hk(String(l.source.line || 1))}" data-res-open-ctx="${hk('Copybook · ' + (l.source.member || (l.source.path || '').split('/').pop()))}" data-res-embed="copybook">Open full source</button>` : ''}<button type="button" class="zl-copy-btn" data-copy-code>Copy</button></div></div><pre class="zl-code-block">${highlightInlineCode(l.source.text, 'COBOL')}</pre></div>` : ''}
          </div>
        `;
      } else if (schema && schema.kind === 'db2') {
        const cols = schema.columns || [];
        const ddlPath = schema.source || dev?.file || '';
        bodyHtml += `
          <div class="zl-detail-sec">
            <h2>DB2 Columns (${cols.length})</h2>
            <div class="zl-table-scroll zl-table-compact zl-detail-list">
              <div class="zl-table-hdr">
                <div class="zl-col-1">#</div>
                <div class="zl-col-4">Column</div>
                <div class="zl-col-3">SQL Type</div>
                <div class="zl-col-2">Nullable</div>
                <div class="zl-col-2 zl-right">Key</div>
              </div>
              <div class="zl-table-body">
                ${cols.map((c) => `
                  <div class="zl-row zl-row-static">
                    <div class="zl-col-1 zl-mono zl-cell-muted">${h(c.pos ?? '—')}</div>
                    <div class="zl-col-4 zl-mono zl-cell-title zl-trunc" title="${hk(c.n)}">${cvEnabled && ddlPath && c.n ? `<button type="button" class="zl-sym-btn" data-res-sym-path="${hk(ddlPath)}" data-res-sym-query="${hk(c.n)}" data-res-sym-ctx="${hk(`DB2 column · ${item.name}.${c.n}`)}" data-res-embed="schema" title="Find ${hk(c.n)} in ${hk(ddlPath)}">${h(c.n)}</button>` : h(c.n)}</div>
                    <div class="zl-col-3 zl-mono zl-cell-muted zl-trunc" title="${hk(c.type)}">${h(c.type)}</div>
                    <div class="zl-col-2 zl-mono zl-cell-muted zl-trunc">${c.nullable ? 'YES' : 'NOT NULL'}</div>
                    <div class="zl-col-2 zl-right">${c.pk ? '<span class="zl-badge blue">PK</span>' : '<span class="zl-cell-muted">—</span>'}</div>
                  </div>
                `).join('')}
              </div>
            </div>
          </div>
          ${schema.text ? `<div class="zl-detail-sec"><div class="zl-code-hdr"><h2>DDL (${h(ddlPath)})</h2><div class="zl-code-hdr-actions">${cvEnabled && ddlPath ? `<button type="button" class="zl-copy-btn" data-res-open-code="${hk(ddlPath)}" data-res-open-line="1" data-res-open-ctx="${hk('DB2 DDL · ' + item.name)}" data-res-embed="schema">Open full source</button>` : ''}<button type="button" class="zl-copy-btn" data-copy-code>Copy</button></div></div><pre class="zl-code-block">${highlightInlineCode(schema.text, 'SQL')}</pre></div>` : ''}
        `;
      } else if (schema && schema.kind === 'ims') {
        const fields = schema.fields || [];
        const psbs = schema.psbs || [];
        const dbdPath = schema.source || dev?.file || '';
        bodyHtml += `
          <div class="zl-detail-sec">
            <h2>IMS Segment Fields (${h(schema.database || '')}${schema.parent ? ` · parent ${h(schema.parent)}` : ''} · ${h(schema.bytes || 0)} bytes)</h2>
            <div class="zl-table-scroll zl-table-compact zl-detail-list">
              <div class="zl-table-hdr">
                <div class="zl-col-2">Offset</div>
                <div class="zl-col-2">Length</div>
                <div class="zl-col-4">Field</div>
                <div class="zl-col-2">Type</div>
                <div class="zl-col-2 zl-right">Key</div>
              </div>
              <div class="zl-table-body">
                ${fields.map((f) => {
                  const offNum = Number(f.off ?? 0);
                  const offTxt = Number.isFinite(offNum) ? offNum + 1 : (f.off ?? '—');
                  return `
                  <div class="zl-row zl-row-static">
                    <div class="zl-col-2 zl-mono zl-cell-muted">${h(offTxt)}</div>
                    <div class="zl-col-2 zl-mono zl-cell-muted">${h(f.len ?? '—')}</div>
                    <div class="zl-col-4 zl-mono zl-cell-title zl-trunc" title="${hk(f.n)}">${cvEnabled && dbdPath && f.n ? `<button type="button" class="zl-sym-btn" data-res-sym-path="${hk(dbdPath)}" data-res-sym-query="${hk(f.n)}" data-res-sym-ctx="${hk(`IMS field · ${item.name}.${f.n}`)}" data-res-embed="schema" title="Find ${hk(f.n)} in ${hk(dbdPath)}">${h(f.n)}</button>` : h(f.n)}</div>
                    <div class="zl-col-2 zl-mono zl-cell-muted zl-trunc">${h(f.type || '')}</div>
                    <div class="zl-col-2 zl-right">${f.key ? `<span class="zl-badge green">${f.unique ? 'SEQ U' : 'KEY'}</span>` : '<span class="zl-cell-muted">—</span>'}</div>
                  </div>
                `;
                }).join('') || '<div class="zl-empty">No segment fields defined.</div>'}
              </div>
            </div>
          </div>
          ${psbs.length ? `
            <div class="zl-detail-sec">
              <h2>PSB Views (${psbs.length})</h2>
              <div class="zl-table-scroll zl-table-compact zl-detail-list">
                <div class="zl-table-hdr">
                  <div class="zl-col-3">PSB</div>
                  <div class="zl-col-3">DBD</div>
                  <div class="zl-col-4">Sensitive Fields</div>
                  <div class="zl-col-2 zl-right">PROCOPT</div>
                </div>
                <div class="zl-table-body">
                  ${psbs.map((p) => {
                    const psbPath = p.psb ? psbPathByName.get(String(p.psb).toUpperCase()) || '' : '';
                    const psbTarget = psbPath || dbdPath;
                    const psbCell = cvEnabled && psbTarget && p.psb
                      ? `<button type="button" class="zl-sym-btn" data-res-sym-path="${hk(psbTarget)}" data-res-sym-query="${hk(psbPath ? item.name : p.psb)}" data-res-sym-ctx="${hk(`IMS PSB · ${p.psb}`)}"${psbPath ? '' : ' data-res-embed="schema"'} title="View ${hk(p.psb)} in ${hk(psbTarget)}">${h(p.psb)}</button>`
                      : h(p.psb);
                    return `
                    <div class="zl-row zl-row-static">
                      <div class="zl-col-3 zl-mono zl-cell-title zl-trunc" title="${hk(p.psb || '')}">${psbCell}</div>
                      <div class="zl-col-3 zl-mono zl-cell-muted zl-trunc" title="${hk(p.dbd || '')}">${h(p.dbd)}</div>
                      <div class="zl-col-4 zl-mono zl-cell-muted zl-trunc" title="${hk((p.fields || []).join(', '))}">${h((p.fields || []).join(', ') || 'All')}</div>
                      <div class="zl-col-2 zl-right zl-mono"><span class="zl-badge">${h(p.procopt || '—')}</span></div>
                    </div>
                  `;
                  }).join('')}
                </div>
              </div>
            </div>
          ` : ''}
          ${schema.text ? `<div class="zl-detail-sec"><div class="zl-code-hdr"><h2>DBD Source (${h(dbdPath)})</h2><div class="zl-code-hdr-actions">${cvEnabled && dbdPath ? `<button type="button" class="zl-copy-btn" data-res-open-code="${hk(dbdPath)}" data-res-open-line="1" data-res-open-ctx="${hk('IMS DBD · ' + item.name)}" data-res-embed="schema">Open full source</button>` : ''}<button type="button" class="zl-copy-btn" data-copy-code>Copy</button></div></div><pre class="zl-code-block">${highlightInlineCode(schema.text, 'DBD')}</pre></div>` : ''}
        `;
      } else {
        bodyHtml += '<div class="zl-empty">No copybook layout, DDL, or DBD was recorded for this resource in the scan.</div>';
      }

      // Deduplicate readers/writers into a single row per program, and include DB2/IMS graph link users
      const fileByPath = new Map(files.map((f) => [f.p, f]));
      const userModes = new Map();
      const noteUser = (p, mode) => {
        if (!p) return;
        if (!userModes.has(p)) userModes.set(p, { read: false, write: false, ref: false });
        userModes.get(p)[mode] = true;
      };
      for (const p of ds?.writers || []) noteUser(p, 'write');
      for (const p of ds?.readers || []) noteUser(p, 'read');
      const targetIds = new Set([item.id].filter(Boolean));
      if (dev) {
        if (dev.kind === 'db2_table') targetIds.add('n:ext.db2.' + dev.name);
        if (dev.kind === 'ims_segment') {
          targetIds.add('n:ext.ims.' + dev.name);
          if (dev.schema?.database) targetIds.add('n:ext.ims.' + dev.schema.database);
        }
      }
      for (const l of links) {
        if (l.a && l.a.startsWith('f:') && targetIds.has(l.b)) {
          noteUser(l.a.slice(2), 'ref');
        }
      }
      const userRows = [...userModes.entries()].map(([p, m]) => {
        const badge = m.read && m.write
          ? { text: 'Read / Write', cls: 'peach' }
          : m.write
            ? { text: 'Writer', cls: 'peach' }
            : m.read
              ? { text: 'Reader', cls: 'blue' }
              : { text: 'Uses', cls: '' };
        const onMap = SC.exists('f:' + p);
        const canOpen = onMap || fileByPath.has(p);
        return { p, badge, onMap, canOpen };
      });
      const refsHtml = userRows.length ? `
        <div class="zl-detail-sec">
          <h2>Programs &amp; Jobs Using This Resource (${userRows.length})</h2>
          <div class="zl-table-scroll zl-table-compact zl-detail-list">
            <div class="zl-table-hdr">
              <div class="zl-col-8">Program / Member</div>
              <div class="zl-col-4 zl-right">Access</div>
            </div>
            <div class="zl-table-body">
              ${userRows.map((u) => `
                <div class="zl-row ${u.canOpen ? 'zl-res-ref' : 'zl-row-static'}" ${u.canOpen ? `tabindex="0" role="button" data-ref="${hk('f:' + u.p)}" data-path="${hk(u.p)}" title="Click to open ${hk(u.p)} ${u.onMap ? 'in the map' : 'details'}"` : ''}>
                  <div class="zl-col-8 zl-mono zl-cell-title zl-trunc" title="${hk(u.p)}">${h(u.p)}</div>
                  <div class="zl-col-4 zl-right zl-detail-row-act"><span class="zl-badge ${u.badge.cls}">${h(u.badge.text)}</span>${cvEnabled ? `<button type="button" class="zl-inline-code-btn" data-res-user-code="${hk(u.p)}" data-res-user-ctx="${hk(`Resource · ${item.name} · ${u.badge.text}`)}" title="View source of ${hk(u.p)}" aria-label="View source of ${hk(u.p)}">${ICONS.code}</button>` : ''}</div>
                  ${u.canOpen ? '<span class="zl-row-arrow">→</span>' : ''}
                </div>
              `).join('')}
            </div>
          </div>
        </div>
      ` : '';

      main.innerHTML = `
        <div class="zl-page">
          <div class="zl-detail-topbar">
            <div class="zl-detail-topbar-left">
              <button type="button" class="zl-back-btn" id="zl-res-back" aria-label="Back to Resources" title="Back to Resources">←</button>
              <div id="zl-res-crumb"></div>
            </div>
            <div class="zl-detail-actions-right"></div>
          </div>
          <header class="zl-page-hdr zl-detail-hdr">
            <div class="zl-detail-hdr-main">
              <div class="zl-detail-title-row">
                <h1 class="zl-mono">${h(item.name)}</h1>
                <span class="zl-badge ${item.type === 'DB2' ? 'blue' : item.type === 'IMS' ? 'green' : ''}">${h(item.badge)}</span>
              </div>
              ${(dev?.summary || item.usage) ? `<p>${h(dev?.summary || item.usage)}</p>` : ''}
              <div class="zl-detail-actions">
                ${cvEnabled && resSrc?.path ? `<button type="button" class="zl-btn zl-btn-primary zl-code-btn-primary" id="zl-res-source" aria-label="View source of ${hk(resSrc.label)}">${ICONS.code}<span>View source</span></button>` : ''}
                <button type="button" class="zl-btn zl-btn-ghost" id="zl-res-lineage" title="View data lineage for ${hk(item.name)}">Lineage →</button>
                ${item.id && SC.exists(item.id) ? `<button type="button" class="zl-btn zl-btn-ghost" id="zl-res-map" title="Open ${hk(item.name)} in interactive map">Map →</button>` : ''}
              </div>
            </div>
          </header>
          ${bodyHtml}
          ${refsHtml}
        </div>
      `;

      const crumbSlot = document.getElementById('zl-res-crumb');
      if (crumbSlot) {
        crumbSlot.replaceWith(buildBreadcrumb([
          { label: 'Resources', onClick: goBackToResources },
          { label: item.name },
        ]));
      }

      document.getElementById('zl-res-back').addEventListener('click', goBackToResources);
      const actionsRight = main.querySelector('.zl-detail-actions-right');
      if (actionsRight) {
        const resKey = resourceDetailKey(item);
        const pinBtn = S.renderPinButton?.({
          key: `res:${resKey}`,
          label: item.name,
          sub: item.layout || item.badge || '',
          kind: item.badge || 'Resource',
          view: 'resources',
          detail: resKey,
          codePath: resSrc?.path || '',
        });
        if (pinBtn) actionsRight.appendChild(pinBtn);
        const copyBtn = S.renderCopyLinkButton?.({
          title: `Copy shareable link to ${item.name}`,
        });
        if (copyBtn) actionsRight.appendChild(copyBtn);
      }
      document.getElementById('zl-res-source')?.addEventListener('click', (ev) => {
        if (!resSrc?.path) return;
        openCode(resSrc.path, {
          line: resSrc.line || 1,
          label: resSrc.label || item.name,
          context: resSrc.ctx || '',
          embeddedText: resSrc.embeddedText || '',
          embeddedLine: resSrc.embeddedLine || 1,
          triggerEl: ev.currentTarget,
        });
      });
      document.getElementById('zl-res-lineage')?.addEventListener('click', () => window.ZL_OPEN_LINEAGE?.(lineageName(item), lineageKind(item)));
      document.getElementById('zl-res-map')?.addEventListener('click', () => openInMap(item.id));
      main.querySelectorAll('[data-lidx]').forEach((b) => b.addEventListener('click', () => { layoutIdx = +b.dataset.lidx; recIdx = 0; viewIdx = 0; draw(); }));
      main.querySelectorAll('[data-ridx]').forEach((b) => b.addEventListener('click', () => { recIdx = +b.dataset.ridx; viewIdx = 0; draw(); }));
      main.querySelectorAll('[data-vidx]').forEach((b) => b.addEventListener('click', () => { viewIdx = +b.dataset.vidx; draw(); }));
      main.querySelectorAll('[data-copy-code]').forEach((b) => b.addEventListener('click', () => {
        const pre = b.closest('.zl-detail-sec')?.querySelector('pre.zl-code-block');
        if (pre) copyText(pre.textContent, b);
      }));
      main.querySelectorAll('[data-res-open-code]').forEach((b) => b.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        const lCur = layouts[layoutIdx] || layouts[0];
        const embedKind = b.dataset.resEmbed;
        const embeddedText = embedKind === 'copybook' ? (lCur?.source?.text || '') : (schema?.text || '');
        const embeddedLine = embedKind === 'copybook' ? (lCur?.source?.line || 1) : 1;
        openCode(b.dataset.resOpenCode, {
          line: +b.dataset.resOpenLine || 1,
          context: b.dataset.resOpenCtx || '',
          embeddedText,
          embeddedLine,
          triggerEl: b,
        });
      }));
      main.querySelectorAll('[data-res-sym-path]').forEach((b) => b.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        const lCur = layouts[layoutIdx] || layouts[0];
        const embedKind = b.dataset.resEmbed;
        const opts = {
          query: b.dataset.resSymQuery || '',
          context: b.dataset.resSymCtx || '',
          triggerEl: b,
        };
        if (embedKind === 'copybook' && lCur?.source?.text) {
          opts.embeddedText = lCur.source.text;
          opts.embeddedLine = lCur.source.line || 1;
        } else if (embedKind === 'schema' && schema?.text) {
          opts.embeddedText = schema.text;
          opts.embeddedLine = 1;
        }
        openCode(b.dataset.resSymPath, opts);
      }));
      main.querySelectorAll('[data-res-user-code]').forEach((b) => b.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        openCode(b.dataset.resUserCode, { context: b.dataset.resUserCtx || '', triggerEl: b });
      }));
      bindRowActivation(main, '.zl-res-ref', (el) => {
        const ref = el.dataset.ref;
        if (ref && SC.exists(ref)) openInMap(ref);
        else {
          const f = fileByPath.get(el.dataset.path);
          if (f) {
            const isCopy = f.kind === 'copybook' || /\.(cpy|copy)$/i.test(f.p || '');
            S.setView?.('programs', { skipRender: true, skipPush: true });
            S.renderProgramDetail?.(
              {
                path: f.p,
                name: f.name || f.p.split('/').pop(),
                lang: isCopy ? 'COPYBOOK' : (f.l || f.kind || '').toUpperCase(),
                desc: f.d || '',
                loc: f.loc || 0,
              },
              () => {
                S.setView?.('resources', { skipRender: true, skipPush: true });
                renderResourceDetail(item, { replace: true });
              },
              'Back to Resource',
            );
          }
        }
      });
    }
    draw();
  }

  // The Data Lineage store kind of a Resources item, so two stores with one
  // name (a dataset and a DB2 table) open the lineage of the one clicked.
  // Every IMS item is a segment store: an outside ext.ims card (badge
  // 'IMS DB') comes from a uses_ims_segment link, and lineage keeps no
  // database-level IMS stores.
  function lineageKind(item) {
    if (item.dataset) return 'dataset';
    if (item.type === 'DB2') return 'db2_table';
    if (item.type === 'IMS') return 'ims_segment';
    return 'dataset';
  }

  // The Data Lineage store name of a Resources item: an IMS segment with
  // its database (DB1.SEG), so a segment two DBDs define opens the one shown.
  function lineageName(item) {
    const db = item.type === 'IMS' ? item.devres?.schema?.database : '';
    return db ? `${db}.${item.name}` : item.name;
  }

  function renderResources() {
    const main = S.main;
    if (!main) return;
    const items = resourceItems();
    const counts = {
      all: items.length,
      VSAM: items.filter((x) => x.type === 'VSAM').length,
      DB2: items.filter((x) => x.type === 'DB2').length,
      IMS: items.filter((x) => x.type === 'IMS').length,
      CICS: items.filter((x) => x.type === 'CICS').length,
    };

    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Resources</h1>
            <p>IMS, DB2, VSAM datasets, and shared data</p>
          </div>
          ${searchBoxHtml('zl-res-search', 'Search resource, type, or layout...', resourcesState.query)}
        </header>
        <div class="zl-filter-bar" id="zl-res-pills">
          <button type="button" class="zl-filter-pill ${resourcesState.activeType === 'all' ? 'active' : ''}" aria-pressed="${resourcesState.activeType === 'all' ? 'true' : 'false'}" data-type="all">All (${counts.all})</button>
          <button type="button" class="zl-filter-pill ${resourcesState.activeType === 'VSAM' ? 'active' : ''}" aria-pressed="${resourcesState.activeType === 'VSAM' ? 'true' : 'false'}" data-type="VSAM">Datasets / VSAM (${counts.VSAM})</button>
          <button type="button" class="zl-filter-pill ${resourcesState.activeType === 'DB2' ? 'active' : ''}" aria-pressed="${resourcesState.activeType === 'DB2' ? 'true' : 'false'}" data-type="DB2">DB2 Tables (${counts.DB2})</button>
          <button type="button" class="zl-filter-pill ${resourcesState.activeType === 'IMS' ? 'active' : ''}" aria-pressed="${resourcesState.activeType === 'IMS' ? 'true' : 'false'}" data-type="IMS">IMS Databases (${counts.IMS})</button>
          <button type="button" class="zl-filter-pill ${resourcesState.activeType === 'CICS' ? 'active' : ''}" aria-pressed="${resourcesState.activeType === 'CICS' ? 'true' : 'false'}" data-type="CICS">CICS Files (${counts.CICS})</button>
        </div>
        <div class="zl-table-scroll zl-res-table">
          <div class="zl-table-hdr">
            <button type="button" class="zl-sort-btn" data-sort="name" aria-sort="none"><span>Resource</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn" data-sort="type" aria-sort="none"><span>Type</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn" data-sort="layout" aria-sort="none"><span>Layout / Schema</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn right" data-sort="score" aria-sort="none"><span>Usage</span>${ICONS.sort}</button>
            <div class="zl-right">Action</div>
          </div>
          <div class="zl-table-body" id="zl-res-body"></div>
        </div>
        <div class="zl-empty" id="zl-res-empty" hidden>No resources match your current filter.</div>
        <div class="zl-pager">
          <span id="zl-res-count"></span>
          <div class="zl-pager-btns" id="zl-res-pager-btns">
            <button type="button" id="zl-res-prev">← Prev</button>
            <span id="zl-res-page"></span>
            <button type="button" id="zl-res-next">Next →</button>
          </div>
        </div>
      </div>
    `;

    const body = document.getElementById('zl-res-body');
    const empty = document.getElementById('zl-res-empty');
    const countEl = document.getElementById('zl-res-count');
    const pageEl = document.getElementById('zl-res-page');
    const pagerBtns = document.getElementById('zl-res-pager-btns');
    const prevBtn = document.getElementById('zl-res-prev');
    const nextBtn = document.getElementById('zl-res-next');
    let currentSlice = [];
    const activateResRow = (el) => {
      const it = currentSlice[+el.dataset.ridx];
      if (it) renderResourceDetail(it);
    };

    const renderResRowHtml = (r, i, cvEnabled) => {
      const hasLayout = (r.dataset?.layouts || []).length > 0;
      const flaskTip = hasLayout
        ? 'Generate test data from layout'
        : 'No COBOL record layout for this resource';
      const src = cvEnabled ? resourceSourceInfo(r) : null;
      const codeBtn = cvEnabled
        ? (src?.path
          ? `<button type="button" class="zl-icon-btn" data-res-code="${i}" title="${hk('View source of ' + src.path)}" aria-label="${hk('View source of ' + r.name)}">${ICONS.code}</button>`
          : `<button type="button" class="zl-icon-btn" disabled title="No source file recorded for this resource" aria-label="Source file unavailable">${ICONS.code}</button>`)
        : '';
      return `
        <div class="zl-row" tabindex="0" role="button" data-ridx="${i}" title="Click to inspect ${hk(r.name)} (${hk(r.badge)}) fields &amp; usage">
          <div class="zl-mono zl-cell-title zl-trunc" title="${hk(r.name)}">${h(r.name)}</div>
          <div><span class="zl-badge zl-badge-trunc ${r.type === 'DB2' ? 'blue' : r.type === 'IMS' ? 'green' : ''}" title="${hk(r.badge)}">${h(r.badge)}</span></div>
          <div class="zl-mono zl-cell-muted zl-trunc" title="${hk(r.layout)}">${h(r.layout)}</div>
          <div class="zl-right zl-mono zl-cell-muted zl-trunc" title="${hk(r.usage)}">${h(r.usage)}</div>
          <div class="zl-right">
            <div class="zl-icon-actions">
              <button type="button" class="zl-icon-btn" data-res-inspect="${i}" title="Inspect fields &amp; usage" aria-label="Inspect fields &amp; usage">${ICONS.search}</button>
              <button type="button" class="zl-icon-btn" data-res-lineage="${i}" title="View data lineage" aria-label="View data lineage">${ICONS.lineage}</button>
              <button type="button" class="zl-icon-btn" ${hasLayout ? '' : 'disabled'} data-res-data="${i}" title="${hk(flaskTip)}" aria-label="${hk(flaskTip)}">${ICONS.flask}</button>
              ${codeBtn}
            </div>
          </div>
        </div>
      `;
    };

    const bindResRowRange = (slice, rowNodes) => {
      if (!rowNodes.length) return;
      bindRowActivation({ querySelectorAll: () => rowNodes }, '.zl-row', activateResRow);
      for (const row of rowNodes) {
        row.querySelectorAll('[data-res-inspect]').forEach((btn) => {
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            const it = slice[+btn.dataset.resInspect];
            if (it) renderResourceDetail(it);
          });
        });
        row.querySelectorAll('[data-res-lineage]').forEach((btn) => {
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            const it = slice[+btn.dataset.resLineage];
            if (it) window.ZL_OPEN_LINEAGE?.(lineageName(it), lineageKind(it));
          });
        });
        row.querySelectorAll('[data-res-data]').forEach((btn) => {
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            const it = slice[+btn.dataset.resData];
            if (it && (it.dataset?.layouts || []).length) S.renderResourceTestData?.(it);
          });
        });
        row.querySelectorAll('[data-res-code]').forEach((btn) => {
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            const it = slice[+btn.dataset.resCode];
            const src = resourceSourceInfo(it);
            if (src?.path) {
              openCode(src.path, {
                line: src.line || 1,
                label: src.label || it.name,
                context: src.ctx || '',
                embeddedText: src.embeddedText || '',
                embeddedLine: src.embeddedLine || 1,
                triggerEl: btn,
              });
            }
          });
        });
      }
    };

    function draw() {
      const q = resourcesState.query.trim().toLowerCase();
      let list = items.filter((r) => (resourcesState.activeType === 'all' || r.type === resourcesState.activeType)
        && (!q || String(r.name || '').toLowerCase().includes(q) || String(r.layout || '').toLowerCase().includes(q) || String(r.badge || '').toLowerCase().includes(q)));
      if (resourcesState.sortKey) {
        const k = resourcesState.sortKey;
        list = list.slice().sort((a, b) => {
          const cmp = k === 'score' ? a.score - b.score : String(a[k]).localeCompare(String(b[k]));
          return resourcesState.sortDir === 'asc' ? cmp : -cmp;
        });
      }
      updateSortHeaders(main, resourcesState.sortKey, resourcesState.sortDir);
      const total = list.length;
      const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
      if (resourcesState.page > pages) resourcesState.page = pages;
      const start = (resourcesState.page - 1) * PAGE_SIZE;
      const slice = list.slice(start, start + PAGE_SIZE);
      currentSlice = slice;
      empty.hidden = total > 0;
      const cvEnabled = hasCodeViewer();
      body.innerHTML = slice.map((r, i) => renderResRowHtml(r, i, cvEnabled)).join('');
      bindResRowRange(slice, [...body.querySelectorAll('.zl-row')]);
      countEl.textContent = total ? `Showing ${start + 1}–${Math.min(start + PAGE_SIZE, total)} of ${total} resources` : '0 resources';
      pageEl.textContent = `Page ${resourcesState.page} of ${pages}`;
      pagerBtns.hidden = pages <= 1;
      prevBtn.disabled = resourcesState.page <= 1;
      nextBtn.disabled = resourcesState.page >= pages;
    }
    bindSearchBox('zl-res-search', (val) => { resourcesState.query = val; resourcesState.page = 1; draw(); });
    main.querySelectorAll('#zl-res-pills .zl-filter-pill').forEach((b) => {
      b.addEventListener('click', () => {
        resourcesState.activeType = b.dataset.type;
        resourcesState.page = 1;
        main.querySelectorAll('#zl-res-pills .zl-filter-pill').forEach((x) => {
          const on = x === b;
          x.classList.toggle('active', on);
          x.setAttribute('aria-pressed', String(on));
        });
        draw();
      });
    });
    main.querySelectorAll('.zl-sort-btn').forEach((b) => {
      b.addEventListener('click', () => {
        const k = b.dataset.sort;
        resourcesState.sortDir = resourcesState.sortKey === k && resourcesState.sortDir === 'asc' ? 'desc' : 'asc';
        resourcesState.sortKey = k;
        resourcesState.page = 1;
        draw();
      });
    });
    prevBtn.addEventListener('click', () => { if (resourcesState.page > 1) { resourcesState.page--; draw(); } });
    nextBtn.addEventListener('click', () => { if (!nextBtn.disabled) { resourcesState.page++; draw(); } });
    S.bindListKeyNav?.(main, {
      rowSelector: '.zl-row',
      onActivate: activateResRow,
      onPrevPage: () => { if (resourcesState.page > 1) { resourcesState.page--; draw(); } },
      onNextPage: () => { if (!nextBtn.disabled) { resourcesState.page++; draw(); } },
    });
    draw();
  }

  S.lineageKind = lineageKind;
  S.lineageName = lineageName;
  S.resourceDetailKey = resourceDetailKey;
  S.renderResourceDetail = renderResourceDetail;
  S.registerDetailHandler?.('resources', (detailParam, opts = {}) => {
    const raw = String(detailParam || '').trim();
    if (!raw) return false;
    const detailOpts = {
      skipPush: Boolean(opts?.skipPush),
      fromHash: Boolean(opts?.fromHash),
    };
    if (raw.startsWith('testdata:')) {
      const key = raw.slice('testdata:'.length);
      const it = findResourceByKey(key);
      if (!it || !(it.dataset?.layouts || []).length || typeof S.renderResourceTestData !== 'function') return false;
      S.renderResourceTestData(it, detailOpts);
      return true;
    }
    const it = findResourceByKey(raw);
    if (!it) return false;
    renderResourceDetail(it, detailOpts);
    return true;
  });
  S.registerView('resources', renderResources);
})();
