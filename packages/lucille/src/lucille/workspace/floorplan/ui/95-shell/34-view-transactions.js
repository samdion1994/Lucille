// lucille: Stitch shell Transactions view (CICS and IMS online entry points + End-to-End Chain detail).
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;
  const {
    SC,
    G,
    h,
    hk,
    PAGE_SIZE,
    ICONS,
    files,
    nodes,
    routes,
    screens,
    datasets,
    codeMap,
    flowById,
    resourceItems,
    searchBoxHtml,
    bindSearchBox,
    formatLangLabel,
    updateSortHeaders,
    bindRowActivation,
    hasCodeViewer,
    openCode,
  } = S;

  const SEQ_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="6" y1="4" x2="6" y2="20"/><line x1="18" y1="4" x2="18" y2="20"/><path d="M6 8h11m-3-3 3 3-3 3"/><path d="M18 16H7m3-3-3 3 3 3"/></svg>';

  function tagBadgeClass(t) {
    if (t === 'DB2' || t === 'BMS' || t === 'MFS') return 'blue';
    if (t === 'IMS') return 'green';
    if (t === 'MQ') return 'peach';
    return 'muted';
  }

  function accessBadgeClass(role) {
    const r = String(role || '').toUpperCase();
    if (r === 'WRITE' || r === 'CREATE' || r === 'DELETE') return 'peach';
    if (r === 'UPDATE') return 'yellow';
    if (r === 'READ') return 'blue';
    return 'muted';
  }

  function normalizeStoreId(rawId) {
    const raw = String(rawId || '').trim();
    const withoutN = raw.replace(/^n:/, '');
    let kind = 'DATA';
    if (withoutN.includes('ext.db2.')) kind = 'DB2';
    else if (withoutN.includes('ext.ims.')) kind = 'IMS';
    else if (withoutN.includes('ext.cics.')) kind = 'CICS';
    else if (withoutN.includes('ext.mq.')) kind = 'MQ';
    else if (withoutN.includes('ext.datasets.')) kind = 'VSAM';
    const name = withoutN
      .replace(/^ext\.(?:datasets|db2|ims|cics|mq)\./, '')
      .replace(/^ext\./, '');
    return { name, kind };
  }

  function makeResourceFinder() {
    let cachedItems = null;
    const getItems = () => {
      if (!cachedItems) cachedItems = typeof resourceItems === 'function' ? resourceItems() : [];
      return cachedItems;
    };
    return function findResource(name, kindHint = '') {
      const clean = String(name || '').trim();
      if (!clean) return null;
      if (typeof S.rel?.findResourceItem === 'function') {
        const hit = S.rel.findResourceItem(clean, kindHint);
        if (hit) return hit;
      }
      const items = getItems();
      const up = clean.toUpperCase();
      const stripped = normalizeStoreId(clean).name.toUpperCase();
      const exact = items.find((it) => {
        const itName = String(it.name || '').toUpperCase();
        const itId = String(it.id || '').toUpperCase();
        return itName === up || itName === stripped || itId === up || itId === ('N:' + up);
      });
      if (exact) return exact;
      const suffix = items.find((it) => {
        const itName = String(it.name || '').toUpperCase();
        return itName.endsWith('.' + stripped) || stripped.endsWith('.' + itName);
      });
      if (suffix) return suffix;
      return items.find((it) => (it.dataset?.cics_files || []).some((cf) => String(cf).toUpperCase() === stripped)) || null;
    };
  }

  function buildScreenItem(s) {
    const prog = (s.file || '').split('/').pop().replace(/\.[^.]+$/, '');
    const tags = Array.isArray(s.tags) && s.tags.length ? s.tags : (s.fw ? [s.fw] : []);
    const bmsCount = (s.behind || []).filter((b) => b.kind === 'part').length;
    const hasBehind = (s.behind || []).some((b) => SC.exists?.(b.id));
    const fallbackDesc = `${bmsCount ? bmsCount + ' BMS map' + (bmsCount > 1 ? 's' : '') : 'Screen program'}`;
    const rawDesc = s.description || fallbackDesc;
    const shortDesc = String(s.description || '').replace(/^(?:CICS|IMS)\s+transaction\s+\S+\s+starts\s+program\s+\S+[:.\s—-]+/i, '').trim() || rawDesc;
    return {
      id: s.id || s.file,
      name: s.name || s.url || prog,
      entry: s.url || '—',
      prog,
      file: s.file || '',
      desc: shortDesc,
      fullDesc: rawDesc,
      tags,
      journey: s.journey && flowById.has(s.journey) ? s.journey : '',
      hasBehind,
      raw: s,
    };
  }

  function buildTxItems() {
    const screenByFile = new Map(screens.map((s) => [s.file, s]));
    // a route's method says what it is: TRAN is a CICS transaction (graph.py),
    // whatever else its program's screen is tagged with
    const routeKind = (r, sc) => (r.m === 'TRAN' ? 'cics'
      : (r.m || '').toUpperCase().includes('IMS') || (sc?.tags || []).includes('IMS') ? 'ims' : 'cics');
    const imsRouteFiles = new Set(routes.filter((r) => routeKind(r, screenByFile.get(r.f)) === 'ims').map((r) => r.f).filter(Boolean));

    const buildTxItem = (r, sc) => {
      const prog = (r.f || '').split('/').pop().replace(/\.[^.]+$/, '');
      const kind = routeKind(r, sc);
      const flowId = sc?.journey || ('tran.' + r.p);
      const flow = flowById.get(flowId);

      // Count unique programs behind this transaction
      const progRefs = new Set();
      if (r.f) progRefs.add(r.f);
      if (sc?.behind) {
        for (const b of sc.behind) {
          if (b.id?.startsWith('f:') && (b.kind === 'screen' || b.kind === 'server')) progRefs.add(b.id.slice(2));
        }
      }
      if (flow?.steps) {
        for (const s of flow.steps) {
          if (s.ref?.startsWith('f:')) progRefs.add(s.ref.slice(2));
        }
      }

      // Derive tags (CICS, IMS, BMS, DB2, MQ, DATA)
      const tagSet = new Set(Array.isArray(sc?.tags) && sc.tags.length ? sc.tags : [kind.toUpperCase()]);
      const checkNode = (id) => {
        if (!id) return;
        if (id.includes('ext.db2.')) tagSet.add('DB2');
        else if (id.includes('ext.ims.')) tagSet.add('IMS');
        else if (id.includes('ext.mq.')) tagSet.add('MQ');
        else if (id.includes('ext.datasets.')) tagSet.add('DATA');
      };
      for (const b of sc?.behind || []) checkNode(b.id);
      for (const p of progRefs) for (const l of S.linksFrom('f:' + p)) checkNode(l.b);

      return {
        code: r.p || sc?.url || '—',
        desc: sc?.name || r.d || prog,
        prog,
        tags: [...tagSet],
        programs: progRefs.size,
        file: r.f || sc?.file || '',
        kind,
        flowId: flow ? flowId : '',
        route: r,
        screen: sc || null,
      };
    };

    const items = routes.map((r) => buildTxItem(r, screenByFile.get(r.f)));
    // Include IMS screens not already listed as an IMS entry (matches Metrics
    // Card 10); a CICS route for the same program does not stand in for it
    for (const s of screens) {
      if ((s.tags || []).includes('IMS') && s.file && !imsRouteFiles.has(s.file)) {
        items.push(buildTxItem({ p: s.url || s.name || 'IMS', f: s.file, m: 'IMS', d: s.description || s.name }, s));
      }
    }
    return { items, screenByFile };
  }

  function resolveTxTarget(txItemOrCode) {
    const { items, screenByFile } = buildTxItems();
    const fileByPath = new Map(files.map((f) => [f.p, f]));
    if (!txItemOrCode) return null;

    if (typeof txItemOrCode === 'object') {
      const code = String(txItemOrCode.code || txItemOrCode.p || txItemOrCode.url || '').trim();
      const file = String(txItemOrCode.file || txItemOrCode.f || '').trim();
      const match = items.find((it) => (code && it.code === code && (!file || it.file === file)) || (file && it.file === file));
      if (match) {
        return {
          item: match,
          screen: match.screen || (match.file ? screenByFile.get(match.file) : null) || null,
          flow: match.flowId ? flowById.get(match.flowId) || null : null,
          entryFile: match.file ? fileByPath.get(match.file) || null : null,
          fileByPath,
        };
      }
      const sc = txItemOrCode.screen || (file ? screenByFile.get(file) : null) || null;
      const flowId = txItemOrCode.flowId || sc?.journey || (code ? 'tran.' + code : '');
      const flow = flowId ? flowById.get(flowId) || null : null;
      const prog = txItemOrCode.prog || (file ? file.split('/').pop().replace(/\.[^.]+$/, '') : '');
      const kind = txItemOrCode.kind || (String(txItemOrCode.m || '').toUpperCase().includes('IMS') ? 'ims' : 'cics');
      return {
        item: {
          code: code || prog || '—',
          desc: txItemOrCode.desc || sc?.name || txItemOrCode.d || prog,
          prog,
          tags: Array.isArray(txItemOrCode.tags) && txItemOrCode.tags.length ? txItemOrCode.tags : [kind.toUpperCase()],
          programs: Number(txItemOrCode.programs) || (file ? 1 : 0),
          file,
          kind,
          flowId: flow ? flowId : '',
        },
        screen: sc,
        flow,
        entryFile: file ? fileByPath.get(file) || null : null,
        fileByPath,
      };
    }

    const raw = String(txItemOrCode).trim();
    const clean = raw.replace(/^(?:tran:|tran\.|f:)/, '');
    const cleanUp = clean.toUpperCase();
    const match = items.find((it) => (
      it.code.toUpperCase() === cleanUp
      || it.file === clean
      || it.prog.toUpperCase() === cleanUp
      || it.flowId === raw
      || it.flowId === clean
    ));
    if (match) {
      return {
        item: match,
        screen: match.screen || (match.file ? screenByFile.get(match.file) : null) || null,
        flow: match.flowId ? flowById.get(match.flowId) || null : null,
        entryFile: match.file ? fileByPath.get(match.file) || null : null,
        fileByPath,
      };
    }
    return null;
  }

  function isMapPart(path, fileInfo) {
    if (fileInfo) {
      const k = String(fileInfo.kind || '').toLowerCase();
      const l = String(fileInfo.l || '').toUpperCase();
      if (k === 'bms' || k === 'mfs' || l === 'BMS' || l === 'MFS') return true;
    }
    return /\.(bms|mfs)$/i.test(String(path || ''));
  }

  function buildTxChainModel(resolved) {
    const { item, screen, flow, entryFile, fileByPath } = resolved;
    const findResource = makeResourceFinder();
    const nodeById = new Map((nodes || []).map((n) => [n.id, n]));
    const screenByFile = new Map(screens.map((s) => [s.file, s]));

    // 1. Collect programs in the call chain (Entry first, then screen.behind, flow.steps, and CALL/LINK/XCTL BFS)
    const progMap = new Map();
    const addProg = (path, info) => {
      const clean = String(path || '').replace(/^f:/, '').trim();
      if (!clean) return;
      const f = fileByPath.get(clean) || null;
      if (isMapPart(clean, f)) return;
      const existing = progMap.get(clean);
      if (existing) {
        if (info.via && !existing.vias.includes(info.via)) existing.vias.push(info.via);
        if (info.note && !existing.note) existing.note = info.note;
        if (info.calledBy && !existing.calledBy) existing.calledBy = info.calledBy;
        return;
      }
      const name = f?.name || clean.split('/').pop().replace(/\.[^.]+$/, '');
      progMap.set(clean, {
        path: clean,
        name,
        lang: (f?.l || f?.kind || 'COBOL').toUpperCase(),
        desc: f?.d || '',
        loc: f?.loc || 0,
        file: f,
        isEntry: Boolean(info.isEntry),
        vias: info.via ? [info.via] : [],
        calledBy: info.calledBy || '',
        note: info.note || '',
        depth: Number.isFinite(info.depth) ? info.depth : 1,
      });
    };

    if (item.file) {
      addProg(item.file, {
        isEntry: true,
        via: 'ENTRY',
        note: screen?.description || entryFile?.d || `Entry program for transaction ${item.code}`,
        depth: 0,
      });
    }

    for (const b of screen?.behind || []) {
      if (b.id?.startsWith('f:') && (b.kind === 'screen' || b.kind === 'server')) {
        const p = b.id.slice(2);
        addProg(p, {
          isEntry: p === item.file,
          via: b.kind === 'screen' ? 'ENTRY' : 'CALL / LINK',
          calledBy: p === item.file ? '' : (item.prog || ''),
          note: b.note || '',
          depth: p === item.file ? 0 : 1,
        });
      }
    }

    for (const st of flow?.steps || []) {
      if (!st.ref || !st.ref.startsWith('f:')) continue;
      const p = st.ref.slice(2);
      addProg(p, {
        isEntry: p === item.file,
        via: p === item.file ? 'ENTRY' : 'FLOW',
        note: st.note || '',
        depth: p === item.file ? 0 : 1,
      });
    }

    // Bounded BFS over CALL / LINK / XCTL edges from entry & discovered programs
    const bfsQueue = [...progMap.keys()].map((p) => ({ path: p, depth: progMap.get(p).depth }));
    const bfsVisited = new Set(bfsQueue.map((q) => q.path));
    const MAX_DEPTH = 3;
    while (bfsQueue.length) {
      const { path: curPath, depth } = bfsQueue.shift();
      if (depth >= MAX_DEPTH) continue;
      const curName = progMap.get(curPath)?.name || curPath.split('/').pop().replace(/\.[^.]+$/, '');

      // From G.code[curPath].calls: [name, lines, targetPath, via]
      for (const c of codeMap[curPath]?.calls || []) {
        const target = Array.isArray(c) ? c[2] : (c.target || c.path || '');
        const via = (Array.isArray(c) ? c[3] : (c.via || '')) || 'CALL';
        if (!target) continue;
        const cleanTarget = String(target).replace(/^f:/, '');
        if (isMapPart(cleanTarget, fileByPath.get(cleanTarget))) continue;
        addProg(cleanTarget, {
          via: String(via).toUpperCase(),
          calledBy: curName,
          note: `${String(via).toUpperCase()} from ${curName}`,
          depth: depth + 1,
        });
        if (!bfsVisited.has(cleanTarget)) {
          bfsVisited.add(cleanTarget);
          bfsQueue.push({ path: cleanTarget, depth: depth + 1 });
        }
      }

      // From G.links
      for (const l of S.linksFrom('f:' + curPath)) {
        if (!l.b || !l.b.startsWith('f:')) continue;
        const lk = String(l.k || '').toLowerCase();
        if (!['call', 'link', 'xctl', 'exec', 'run'].includes(lk)) continue;
        const cleanTarget = l.b.slice(2);
        if (isMapPart(cleanTarget, fileByPath.get(cleanTarget))) continue;
        const via = String(l.via || (lk === 'call' ? 'CALL' : lk)).toUpperCase();
        addProg(cleanTarget, {
          via,
          calledBy: curName,
          note: `${via} from ${curName}`,
          depth: depth + 1,
        });
        if (!bfsVisited.has(cleanTarget)) {
          bfsVisited.add(cleanTarget);
          bfsQueue.push({ path: cleanTarget, depth: depth + 1 });
        }
      }
    }

    const chainPrograms = [...progMap.values()].sort((a, b) => (a.isEntry ? -1 : b.isEntry ? 1 : a.depth - b.depth));

    // 2. Collect linked 3270 screens / BMS & MFS maps
    const linkedScreens = [];
    const seenScreens = new Set();
    const addScreen = (sc) => {
      if (!sc) return;
      const key = sc.id || sc.file || sc.url || sc.name;
      if (!key || seenScreens.has(key)) return;
      seenScreens.add(key);
      const mapParts = (sc.behind || [])
        .filter((b) => b.kind === 'part' && b.id?.startsWith('f:'))
        .map((b) => b.id.slice(2));
      const bmsMaps = Array.isArray(sc.bms_maps) ? sc.bms_maps : [];
      const mapLabels = [];
      for (const mp of bmsMaps) {
        const lbl = [mp.mapset, mp.map].filter(Boolean).join('.');
        if (lbl && !mapLabels.includes(lbl)) mapLabels.push(lbl);
      }
      if (!mapLabels.length) {
        for (const p of mapParts) {
          const lbl = p.split('/').pop().replace(/\.[^.]+$/, '');
          if (lbl && !mapLabels.includes(lbl)) mapLabels.push(lbl);
        }
      }
      const sourcePath = bmsMaps[0]?.file || mapParts[0] || sc.file || '';
      linkedScreens.push({
        raw: sc,
        screenItem: buildScreenItem(sc),
        name: sc.name || sc.url || (sc.file || '').split('/').pop().replace(/\.[^.]+$/, ''),
        entry: sc.url || item.code,
        tags: Array.isArray(sc.tags) ? sc.tags : [],
        desc: sc.description || '',
        mapLabels,
        hasPreview: bmsMaps.length > 0,
        sourcePath,
      });
    };

    if (screen) addScreen(screen);
    for (const sc of screens) {
      if (sc.url && item.code && String(sc.url).toUpperCase() === String(item.code).toUpperCase()) addScreen(sc);
      if (sc.file && progMap.has(sc.file)) addScreen(sc);
    }
    for (const nx of screen?.next || []) {
      if (nx?.file && screenByFile.has(nx.file)) addScreen(screenByFile.get(nx.file));
    }

    // 3. Collect all data stores reached by programs in the chain
    const storeMap = new Map();
    const noteStore = (rawName, role, kindHint, progName) => {
      const clean = String(rawName || '').trim();
      if (!clean) return;
      const resItem = findResource(clean, kindHint);
      const resolvedName = resItem?.name || clean;
      const key = resolvedName.toUpperCase();
      let st = storeMap.get(key);
      if (!st) {
        st = {
          name: resolvedName,
          kind: resItem?.type || kindHint || 'DATA',
          roles: new Set(),
          programs: new Set(),
          resourceItem: resItem,
        };
        storeMap.set(key, st);
      }
      st.roles.add(String(role || 'USE').toUpperCase());
      if (progName) st.programs.add(progName);
    };

    for (const b of screen?.behind || []) {
      if (b.kind !== 'data' || !b.id) continue;
      const node = nodeById.get(String(b.id).replace(/^n:/, ''));
      const norm = normalizeStoreId(b.id);
      const name = node?.dataset || node?.label || norm.name;
      noteStore(name, 'USE', norm.kind, item.prog || '');
    }

    const crudByPath = new Map();
    for (const m of G.crud?.members || []) {
      const p = String(m.ref || '').replace(/^f:/, '');
      if (p) crudByPath.set(p, m);
    }
    const crudStores = G.crud?.stores || [];

    for (const prog of chainPrograms) {
      const p = prog.path;
      for (const d of codeMap[p]?.data || []) {
        const dName = Array.isArray(d) ? d[0] : (d.name || '');
        const dKind = Array.isArray(d) ? d[1] : (d.kind || '');
        const dAcc = String(Array.isArray(d) ? d[2] : (d.access || '')).toLowerCase();
        if (dAcc.includes('read')) noteStore(dName, 'READ', dKind, prog.name);
        if (dAcc.includes('write') || dAcc.includes('create') || dAcc.includes('update') || dAcc.includes('delete')) {
          noteStore(dName, 'WRITE', dKind, prog.name);
        }
        if (!dAcc.includes('read') && !dAcc.includes('write') && !dAcc.includes('create') && !dAcc.includes('update') && !dAcc.includes('delete')) {
          noteStore(dName, 'USE', dKind, prog.name);
        }
      }

      for (const ds of datasets || []) {
        if ((ds.readers || []).includes(p)) noteStore(ds.name, 'READ', ds.kind, prog.name);
        if ((ds.writers || []).includes(p)) noteStore(ds.name, 'WRITE', ds.kind, prog.name);
      }

      for (const l of S.linksFrom('f:' + p)) {
        if (l.k !== 'data' || !l.b || !l.b.startsWith('n:')) continue;
        const node = nodeById.get(l.b.slice(2));
        const norm = normalizeStoreId(l.b);
        const name = node?.dataset || node?.label || norm.name;
        const hint = String(l.access || l.role || l.d || '').toLowerCase();
        const role = /write|create|output|insert|update|delete/.test(hint)
          ? 'WRITE'
          : /read|select|input|fetch/.test(hint) ? 'READ' : 'USE';
        noteStore(name, role, norm.kind, prog.name);
      }

      const crudMem = crudByPath.get(p);
      if (crudMem && crudMem.ops) {
        for (const [idxStr, letters] of Object.entries(crudMem.ops)) {
          const cs = crudStores[Number(idxStr)];
          if (!cs?.name) continue;
          const lets = String(letters || '').toUpperCase();
          if (lets.includes('R')) noteStore(cs.name, 'READ', cs.kind, prog.name);
          if (lets.includes('C') || lets.includes('U') || lets.includes('D')) noteStore(cs.name, 'WRITE', cs.kind, prog.name);
        }
      }
    }

    const stores = [...storeMap.values()].map((st) => {
      const roles = [...st.roles];
      if (roles.length > 1 && roles.includes('USE')) {
        roles.splice(roles.indexOf('USE'), 1);
      }
      return {
        name: st.name,
        kind: st.kind,
        roles,
        programs: [...st.programs],
        resourceItem: st.resourceItem,
      };
    });

    // Subsystem tags
    const tagSet = new Set(item.tags || []);
    for (const sc of linkedScreens) for (const t of sc.tags) tagSet.add(t);
    for (const st of stores) {
      const k = String(st.kind || '').toUpperCase();
      if (['DB2', 'IMS', 'MQ', 'CICS'].includes(k)) tagSet.add(k);
      else tagSet.add('DATA');
    }

    return {
      item,
      screen,
      flow,
      entryFile,
      linkedScreens,
      chainPrograms,
      stores,
      tags: [...tagSet],
    };
  }

  function renderTransactionDetail(txItemOrCode, returnFn, backLabel = 'Back to Transactions') {
    const main = S.main;
    if (!main) return;

    const resolved = resolveTxTarget(txItemOrCode);
    const backFn = typeof returnFn === 'function' ? returnFn : renderTransaction;
    if (!resolved) {
      main.innerHTML = `
        <div class="zl-page">
          <div class="zl-detail-actions">
            <button type="button" class="zl-back-btn" id="zl-tx-back">← ${h(backLabel)}</button>
          </div>
          <div class="zl-empty">Transaction details were not found in this scan.</div>
        </div>
      `;
      document.getElementById('zl-tx-back')?.addEventListener('click', () => backFn());
      return;
    }

    main.scrollTop = 0;
    const model = buildTxChainModel(resolved);
    const { item, screen, entryFile, linkedScreens, chainPrograms, stores, tags } = model;
    const cvEnabled = hasCodeViewer();
    const selfReturn = () => renderTransactionDetail(txItemOrCode, returnFn, backLabel);
    const selfBackLabel = `Back to ${item.code}`;
    const isIms = item.kind === 'ims';
    const descText = screen?.description || item.desc || entryFile?.d || '';
    const impactTarget = item.file ? 'f:' + item.file : item.code;
    const nbTarget = item.file ? 'f:' + item.file : ('tran:' + item.code);

    const allScreenItems = screens.map((s) => buildScreenItem(s));

    const screensHtml = linkedScreens.length
      ? `<div class="zl-tx-screens-list" id="zl-tx-screens" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:12px;">
          ${linkedScreens.map((sc, idx) => `
            <article class="zl-pipeline-step zl-tx-screen-card" data-tx-screen-idx="${idx}" style="padding:14px 16px;border-radius:10px;border:1px solid var(--hair);background:var(--frappe-mantle);">
              <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:10px;flex-wrap:wrap;">
                <div style="min-width:0;">
                  <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                    <span class="zl-cell-title">${h(sc.name)}</span>
                    ${sc.tags.map((t) => `<span class="zl-badge ${tagBadgeClass(t)}">${h(t)}</span>`).join('')}
                  </div>
                  ${sc.mapLabels.length ? `<div class="zl-cell-sub" style="margin-top:4px;">Mapset: ${h(sc.mapLabels.join(', '))}</div>` : ''}
                </div>
                <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                  <button type="button" class="zl-copy-btn" data-tx-screen-preview="${idx}" title="Preview 3270 screen for ${hk(sc.name)}" aria-label="Preview 3270 screen for ${hk(sc.name)}">Preview 3270 Screen</button>
                  ${cvEnabled && sc.sourcePath ? `<button type="button" class="zl-copy-btn" data-tx-screen-code="${idx}" title="View source of ${hk(sc.sourcePath)}" aria-label="View source of ${hk(sc.name)}">View Source</button>` : ''}
                </div>
              </div>
              ${sc.desc ? `<p class="zl-cell-muted" style="margin:8px 0 0;line-height:1.5;">${h(sc.desc)}</p>` : ''}
            </article>
          `).join('')}
        </div>`
      : `<div class="zl-pipeline-step" id="zl-tx-screens" style="padding:12px 16px;border-radius:10px;border:1px solid var(--hair);background:var(--frappe-mantle);">
          <span class="zl-cell-muted">Headless online entry point — starts <strong class="zl-mono">${h(item.prog || item.code)}</strong> directly (no 3270 screen or BMS/MFS map recorded).</span>
        </div>`;

    const programsHtml = chainPrograms.length
      ? `<div class="zl-table-scroll zl-table-compact">
          <div class="zl-table-hdr">
            <div class="zl-col-3">Program</div>
            <div class="zl-col-2">Stage / Via</div>
            <div class="zl-col-4">Role &amp; Path</div>
            <div class="zl-col-3 zl-right">Action</div>
          </div>
          <div class="zl-table-body" id="zl-tx-programs">
            ${chainPrograms.map((p, idx) => {
              const canInspect = Boolean(p.file);
              const canSource = Boolean(cvEnabled && p.path);
              const canMap = Boolean(p.path && (SC.exists?.('f:' + p.path) ?? true));
              const viaLabel = p.isEntry ? 'ENTRY' : (p.vias[0] || 'CALL');
              const viaCls = p.isEntry ? '' : viaLabel === 'XCTL' ? 'peach' : viaLabel === 'LINK' ? 'green' : 'blue';
              return `
                <div class="zl-row ${canInspect ? 'zl-tx-prog-row' : 'zl-row-static'}" ${canInspect ? `tabindex="0" role="button" data-tx-prog-idx="${idx}" title="Inspect ${hk(p.name)}"` : ''}>
                  <div class="zl-col-3">
                    <div class="zl-mono zl-cell-title zl-trunc" title="${hk(p.name)}">${h(p.name)}</div>
                    <div class="zl-cell-sub">${h(formatLangLabel(p.lang))}</div>
                  </div>
                  <div class="zl-col-2" style="display:flex;gap:4px;flex-wrap:wrap;">
                    <span class="zl-badge ${viaCls}">${h(viaLabel)}</span>
                    ${p.calledBy ? `<span class="zl-cell-sub" title="Called by ${hk(p.calledBy)}">← ${h(p.calledBy)}</span>` : ''}
                  </div>
                  <div class="zl-col-4">
                    <div class="zl-cell-muted zl-trunc" title="${hk(p.note || p.desc)}">${h(p.note || p.desc || '—')}</div>
                    <div class="zl-cell-sub zl-trunc" title="${hk(p.path)}">${h(p.path)}</div>
                  </div>
                  <div class="zl-col-3 zl-right">
                    <div class="zl-icon-actions">
                      ${canInspect ? `<button type="button" class="zl-copy-btn" data-tx-prog-inspect="${idx}" title="Inspect ${hk(p.name)}" aria-label="Inspect ${hk(p.name)}">Inspect</button>` : ''}
                      ${canSource ? `<button type="button" class="zl-icon-btn" data-tx-prog-code="${idx}" title="View source of ${hk(p.path)}" aria-label="View source of ${hk(p.name)}">${ICONS.code}</button>` : ''}
                      ${canMap ? `<button type="button" class="zl-icon-btn" data-tx-prog-map="${idx}" title="Open ${hk(p.name)} on map" aria-label="Open ${hk(p.name)} on map">${ICONS.map}</button>` : ''}
                    </div>
                  </div>
                </div>
              `;
            }).join('')}
          </div>
        </div>`
      : '<div class="zl-empty">No programs were recorded in this transaction call chain.</div>';

    const storesHtml = stores.length
      ? `<div class="zl-table-scroll zl-table-compact">
          <div class="zl-table-hdr">
            <div class="zl-col-4">Data Store</div>
            <div class="zl-col-2">Type</div>
            <div class="zl-col-2">Access</div>
            <div class="zl-col-3">Programs</div>
            <div class="zl-col-1 zl-right">Lineage</div>
          </div>
          <div class="zl-table-body" id="zl-tx-stores">
            ${stores.map((st, idx) => `
              <div class="zl-row zl-tx-store-row" tabindex="0" role="button" data-tx-store-idx="${idx}" title="${hk(st.resourceItem ? 'Inspect ' + st.name : 'View lineage for ' + st.name)}">
                <div class="zl-col-4 zl-mono zl-cell-title zl-trunc" title="${hk(st.name)}">${h(st.name)}</div>
                <div class="zl-col-2"><span class="zl-badge ${tagBadgeClass(st.kind)}">${h(st.kind)}</span></div>
                <div class="zl-col-2" style="display:flex;gap:4px;flex-wrap:wrap;">
                  ${st.roles.map((r) => `<span class="zl-badge ${accessBadgeClass(r)}">${h(r)}</span>`).join('')}
                </div>
                <div class="zl-col-3 zl-mono zl-cell-muted zl-trunc" title="${hk(st.programs.join(', '))}">${h(st.programs.join(', ') || '—')}</div>
                <div class="zl-col-1 zl-right">
                  <button type="button" class="zl-icon-btn" data-tx-store-lineage="${idx}" title="Data lineage for ${hk(st.name)}" aria-label="Data lineage for ${hk(st.name)}">${ICONS.lineage}</button>
                </div>
              </div>
            `).join('')}
          </div>
        </div>`
      : '<div class="zl-empty">No data stores were recorded for programs in this transaction chain.</div>';

    main.innerHTML = `
      <div class="zl-page">
        <div class="zl-detail-actions">
          <button type="button" class="zl-back-btn" id="zl-tx-back">← ${h(backLabel)}</button>
          <div class="zl-detail-actions-right">
            <button type="button" class="zl-back-btn" id="zl-tx-play-map">Play on Map →</button>
            ${cvEnabled ? `<button type="button" class="zl-back-btn" id="zl-tx-seq">${SEQ_ICON}<span>Sequence Diagram</span></button>` : ''}
            ${cvEnabled && item.file ? `<button type="button" class="zl-back-btn zl-code-btn-primary" id="zl-tx-source">${ICONS.code}<span>View Entry Source</span></button>` : ''}
            ${impactTarget ? `<button type="button" class="zl-back-btn" id="zl-tx-impact">Impact →</button>` : ''}
            ${nbTarget ? `<button type="button" class="zl-back-btn" id="zl-tx-neighborhood">Neighborhood</button>` : ''}
          </div>
        </div>
        <header class="zl-page-hdr">
          <div>
            <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:6px;">
              <span class="zl-badge ${isIms ? 'green' : 'blue'}">${isIms ? 'IMS ENTRY' : 'CICS TRANSACTION'}</span>
              <h1 class="zl-mono">${h(item.code)}</h1>
              ${tags.map((t) => `<span class="zl-badge ${tagBadgeClass(t)}">${h(t)}</span>`).join('')}
            </div>
            ${descText ? `<p>${h(descText)}</p>` : ''}
            <p class="zl-mono" style="font-size:12px;color:var(--frappe-subtext0);margin-top:6px;">
              Entry: ${entryFile
                ? `<button type="button" class="zl-path-btn" id="zl-tx-entry-prog" title="Inspect entry program ${hk(item.prog || entryFile.name)}">${h(item.prog || entryFile.name)}</button>`
                : h(item.prog || '—')} · ${linkedScreens.length} ${linkedScreens.length === 1 ? 'screen' : 'screens'} · ${chainPrograms.length} ${chainPrograms.length === 1 ? 'program' : 'programs'} · ${stores.length} ${stores.length === 1 ? 'data store' : 'data stores'}
            </p>
          </div>
        </header>

        <section class="zl-detail-sec" id="zl-tx-screens-sec">
          <h2>1. Entry &amp; 3270 Screen / BMS Map (${linkedScreens.length})</h2>
          ${screensHtml}
        </section>

        <section class="zl-detail-sec" id="zl-tx-programs-sec">
          <h2>2. Programs in Call Chain (${chainPrograms.length})</h2>
          ${programsHtml}
        </section>

        <section class="zl-detail-sec" id="zl-tx-stores-sec">
          <h2>3. Data Stores Reached — DB2 / IMS / VSAM / CICS Files (${stores.length})</h2>
          ${storesHtml}
        </section>
      </div>
    `;

    // Top action bindings
    document.getElementById('zl-tx-back')?.addEventListener('click', () => backFn());
    document.getElementById('zl-tx-play-map')?.addEventListener('click', () => {
      if (item.flowId) S.playInMap(item.flowId);
      else if (item.file) S.openInMap('f:' + item.file);
    });
    document.getElementById('zl-tx-seq')?.addEventListener('click', (ev) => {
      if (typeof window.ZL_OPEN_SEQUENCE !== 'function') return;
      window.ZL_OPEN_SEQUENCE({
        tran: item.code || '',
        path: item.file || '',
        name: item.code || item.prog || item.desc || '',
        kind: item.kind || 'cics',
        triggerEl: ev.currentTarget,
      });
    });
    document.getElementById('zl-tx-source')?.addEventListener('click', (ev) => {
      if (item.file) openCode(item.file, { label: item.prog || item.code, context: `Transaction · ${item.code}`, triggerEl: ev.currentTarget });
    });
    document.getElementById('zl-tx-impact')?.addEventListener('click', () => {
      if (impactTarget) window.ZL_OPEN_IMPACT?.(impactTarget);
    });
    document.getElementById('zl-tx-neighborhood')?.addEventListener('click', () => {
      if (nbTarget) window.ZL_OPEN_NEIGHBORHOOD?.(nbTarget);
    });
    document.getElementById('zl-tx-entry-prog')?.addEventListener('click', () => {
      if (!entryFile) return;
      S.renderProgramDetail?.(
        {
          path: entryFile.p,
          name: entryFile.name || entryFile.p.split('/').pop(),
          lang: (entryFile.l || entryFile.kind || 'COBOL').toUpperCase(),
          desc: entryFile.d || '',
          loc: entryFile.loc || 0,
        },
        selfReturn,
        selfBackLabel
      );
    });

    // Tier 1: Screen actions
    main.querySelectorAll('[data-tx-screen-preview]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const sc = linkedScreens[+btn.dataset.txScreenPreview];
        if (!sc) return;
        if (sc.hasPreview && typeof S.renderScreenDetail === 'function') {
          S.renderScreenDetail(sc.screenItem, allScreenItems, selfReturn);
        } else {
          S.setView?.('screens');
        }
      });
    });
    main.querySelectorAll('[data-tx-screen-code]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const sc = linkedScreens[+btn.dataset.txScreenCode];
        if (sc?.sourcePath) openCode(sc.sourcePath, { label: sc.name, context: `Transaction · ${item.code} · Screen`, triggerEl: btn });
      });
    });

    // Tier 2: Program call chain bindings
    const openProgDetail = (prog) => {
      if (!prog?.file) return;
      S.renderProgramDetail?.(
        {
          path: prog.file.p,
          name: prog.file.name || prog.file.p.split('/').pop(),
          lang: (prog.file.l || prog.file.kind || 'COBOL').toUpperCase(),
          desc: prog.file.d || '',
          loc: prog.file.loc || 0,
        },
        selfReturn,
        selfBackLabel
      );
    };
    bindRowActivation(main, '.zl-tx-prog-row', (el) => openProgDetail(chainPrograms[+el.dataset.txProgIdx]));
    main.querySelectorAll('[data-tx-prog-inspect]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        openProgDetail(chainPrograms[+btn.dataset.txProgInspect]);
      });
    });
    main.querySelectorAll('[data-tx-prog-code]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const prog = chainPrograms[+btn.dataset.txProgCode];
        if (prog?.path) openCode(prog.path, { label: prog.name, context: `Transaction · ${item.code}`, triggerEl: btn });
      });
    });
    main.querySelectorAll('[data-tx-prog-map]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const prog = chainPrograms[+btn.dataset.txProgMap];
        if (prog?.path) S.openInMap('f:' + prog.path);
      });
    });

    // Tier 3: Data store bindings
    bindRowActivation(main, '.zl-tx-store-row', (el) => {
      const st = stores[+el.dataset.txStoreIdx];
      if (!st) return;
      if (st.resourceItem && typeof S.renderResourceDetail === 'function') {
        S.renderResourceDetail(st.resourceItem, selfReturn, selfBackLabel);
      } else {
        window.ZL_OPEN_LINEAGE?.(st.name);
      }
    });
    main.querySelectorAll('[data-tx-store-lineage]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const st = stores[+btn.dataset.txStoreLineage];
        if (st) window.ZL_OPEN_LINEAGE?.(st.name);
      });
    });
  }

  // ---------- View: Transaction ----------
  function renderTransaction() {
    const main = S.main;
    if (!main) return;

    const { items } = buildTxItems();

    let activeKind = 'all', query = '', page = 1, sortKey = null, sortDir = 'asc';
    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Transactions</h1>
            <p>CICS and IMS online entry points</p>
          </div>
          ${searchBoxHtml('zl-tx-search', 'Search transaction, program, or tag...')}
        </header>
        <div class="zl-filter-bar" id="zl-tx-pills">
          <button type="button" class="zl-filter-pill active" aria-pressed="true" data-kind="all">All (${items.length})</button>
          <button type="button" class="zl-filter-pill" aria-pressed="false" data-kind="cics">CICS Transactions (${items.filter((x) => x.kind === 'cics').length})</button>
          <button type="button" class="zl-filter-pill" aria-pressed="false" data-kind="ims">IMS Entry (${items.filter((x) => x.kind === 'ims').length})</button>
        </div>
        <div class="zl-table-scroll zl-tx-table">
          <div class="zl-table-hdr">
            <button type="button" class="zl-sort-btn zl-col-2" data-sort="code" aria-sort="none"><span>Entry Name</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-4" data-sort="desc" aria-sort="none"><span>Description</span>${ICONS.sort}</button>
            <div class="zl-col-2 zl-tx-hdr-hide">Tags</div>
            <button type="button" class="zl-sort-btn zl-col-2 right" data-sort="programs" aria-sort="none"><span>Programs</span>${ICONS.sort}</button>
            <div class="zl-col-2 zl-right zl-tx-hdr-hide">Action</div>
          </div>
          <div class="zl-table-body" id="zl-tx-body"></div>
        </div>
        <div class="zl-empty" id="zl-tx-empty" hidden>No transactions match your current filter.</div>
        <div class="zl-pager">
          <span id="zl-tx-count"></span>
          <div class="zl-pager-btns" id="zl-tx-pager-btns">
            <button type="button" id="zl-tx-prev">← Prev</button>
            <span id="zl-tx-page"></span>
            <button type="button" id="zl-tx-next">Next →</button>
          </div>
        </div>
      </div>
    `;
    const body = document.getElementById('zl-tx-body');
    const empty = document.getElementById('zl-tx-empty');
    const countEl = document.getElementById('zl-tx-count');
    const pageEl = document.getElementById('zl-tx-page');
    const pagerBtns = document.getElementById('zl-tx-pager-btns');
    const prevBtn = document.getElementById('zl-tx-prev');
    const nextBtn = document.getElementById('zl-tx-next');
    function draw() {
      const q = query.trim().toLowerCase();
      let list = items.filter((r) => (activeKind === 'all' || r.kind === activeKind)
        && (!q || r.code.toLowerCase().includes(q) || r.desc.toLowerCase().includes(q) || r.prog.toLowerCase().includes(q) || r.tags.some((t) => t.toLowerCase().includes(q))));
      if (sortKey) {
        list = list.slice().sort((a, b) => {
          const cmp = sortKey === 'programs' ? a.programs - b.programs : String(a[sortKey]).localeCompare(String(b[sortKey]));
          return sortDir === 'asc' ? cmp : -cmp;
        });
      }
      updateSortHeaders(main, sortKey, sortDir);
      const total = list.length;
      const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
      if (page > pages) page = pages;
      const start = (page - 1) * PAGE_SIZE;
      const slice = list.slice(start, start + PAGE_SIZE);
      empty.hidden = total > 0;
      const cvEnabled = hasCodeViewer();
      body.innerHTML = slice.map((r, i) => {
        const mapTip = r.flowId ? 'Trace flow in map' : 'Open in map';
        const seqBtn = cvEnabled
          ? `<button type="button" class="zl-icon-btn zl-seq-icon-btn" data-tx-seq="${i}" title="${hk('Open sequence diagram for ' + r.code)}" aria-label="${hk('Open sequence diagram for ' + r.code)}">${SEQ_ICON}</button>`
          : '';
        const inspectBtn = `<button type="button" class="zl-icon-btn" data-tx-inspect="${i}" title="${hk('Inspect ' + r.code + ' execution chain')}" aria-label="${hk('Inspect ' + r.code)}">${ICONS.search}</button>`;
        const codeBtn = cvEnabled
          ? (r.file
            ? `<button type="button" class="zl-icon-btn" data-tx-code="${i}" title="${hk('View source of ' + r.file)}" aria-label="${hk('View source of ' + (r.prog || r.code))}">${ICONS.code}</button>`
            : `<button type="button" class="zl-icon-btn" disabled title="Source path unavailable" aria-label="Source path unavailable">${ICONS.code}</button>`)
          : '';
        return `
        <div class="zl-row" tabindex="0" role="button" data-flow="${hk(r.flowId)}" data-file="${hk(r.file)}" title="${hk(r.code)} (${hk(r.prog || r.file)}) — Click to ${r.flowId ? 'trace flow' : 'open in map'}">
          <div class="zl-col-2 zl-tx-code"><span class="zl-badge zl-badge-trunc" title="${hk(r.code)}">${h(r.code)}</span></div>
          <div class="zl-col-4 zl-tx-desc">
            <div class="zl-cell-title zl-trunc" title="${hk(r.desc)}">${h(r.desc)}</div>
            ${r.prog && r.prog !== r.desc ? `<div class="zl-cell-sub zl-trunc" title="${hk(r.file)}">${h(r.prog)}</div>` : ''}
          </div>
          <div class="zl-col-2 zl-tx-tags" style="display:flex;gap:4px;flex-wrap:wrap;">
            ${r.tags.map((t) => `<span class="zl-badge ${tagBadgeClass(t)}">${h(t)}</span>`).join('') || '<span class="zl-cell-muted">—</span>'}
          </div>
          <div class="zl-col-2 zl-right zl-mono zl-cell-muted zl-tx-progs">${r.programs} ${r.programs === 1 ? 'program' : 'programs'}</div>
          <div class="zl-col-2 zl-right zl-tx-acts">
            <div class="zl-icon-actions">
              ${seqBtn}
              <button type="button" class="zl-icon-btn" data-tx-map="${i}" title="${hk(mapTip)}" aria-label="${hk(mapTip)}">${ICONS.map}</button>
              ${inspectBtn}
              ${codeBtn}
            </div>
          </div>
        </div>
      `;
      }).join('');
      bindRowActivation(body, '.zl-row', (el) => {
        if (el.dataset.flow) S.playInMap(el.dataset.flow);
        else S.openInMap('f:' + el.dataset.file);
      });
      body.querySelectorAll('[data-tx-seq]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.txSeq];
          if (!r || typeof window.ZL_OPEN_SEQUENCE !== 'function') return;
          window.ZL_OPEN_SEQUENCE({
            tran: r.code || r.name || '',
            path: r.file || '',
            name: r.code || r.prog || r.desc || '',
            kind: r.kind || 'cics',
            triggerEl: btn,
          });
        });
      });
      body.querySelectorAll('[data-tx-map]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.txMap];
          if (!r) return;
          if (r.flowId) S.playInMap(r.flowId);
          else S.openInMap('f:' + r.file);
        });
      });
      body.querySelectorAll('[data-tx-code]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.txCode];
          if (r && r.file) openCode(r.file, { label: r.prog || r.code, context: `Transaction · ${r.code}`, triggerEl: btn });
        });
      });
      body.querySelectorAll('[data-tx-inspect]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.txInspect];
          if (!r) return;
          renderTransactionDetail(r, renderTransaction, 'Back to Transactions');
        });
      });
      countEl.textContent = total ? `Showing ${start + 1}–${Math.min(start + PAGE_SIZE, total)} of ${total} transactions` : '0 transactions';
      pageEl.textContent = `Page ${page} of ${pages}`;
      pagerBtns.hidden = pages <= 1;
      prevBtn.disabled = page <= 1;
      nextBtn.disabled = page >= pages;
    }
    bindSearchBox('zl-tx-search', (val) => { query = val; page = 1; draw(); });
    main.querySelectorAll('#zl-tx-pills .zl-filter-pill').forEach((b) => {
      b.addEventListener('click', () => {
        activeKind = b.dataset.kind;
        page = 1;
        main.querySelectorAll('#zl-tx-pills .zl-filter-pill').forEach((x) => {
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
        sortDir = sortKey === k && sortDir === 'asc' ? 'desc' : 'asc';
        sortKey = k;
        page = 1;
        draw();
      });
    });
    prevBtn.addEventListener('click', () => { if (page > 1) { page--; draw(); } });
    nextBtn.addEventListener('click', () => { page++; draw(); });
    draw();
  }

  S.renderTransactionDetail = renderTransactionDetail;
  S.registerView('transaction', renderTransaction);
})();
