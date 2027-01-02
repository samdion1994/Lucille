// lucille: Interactive SVG Sequence / Execution Flow View (ui/99b-sequence-view.js).
// Visualizes JCL batch step sequences, CICS/IMS online transaction chains, and
// program call chains as interactive SVG sequence diagrams.
// Clicking any interaction arrow opens Dual-Pane Contract View (ZL_OPEN_CONTRACT)
// or falls back to ZL_OPEN_CODE; hovering emits `zl-diagram-sync` for live code sync.
// Exposes window.ZL_OPEN_SEQUENCE(opts) and window.ZL_SEQUENCE_VIEW.
(() => {
  'use strict';

  const SC = typeof window !== 'undefined' ? window.Floorplan : null;

  const escHtml = (s) => String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
  const escAttr = (s) => escHtml(s).replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  const trunc = (text, maxLen) => {
    const fn = typeof window !== 'undefined' ? window.ZL_UTIL?.trunc : null;
    if (fn) return fn(text, maxLen);
    const s = String(text ?? '');
    return s.length > maxLen ? s.slice(0, maxLen - 1) + '…' : s;
  };

  const getGraph = () => (SC && SC.graph) || (typeof window !== 'undefined' && window.FLOORPLAN) || {};

  const MAX_BFS_DEPTH = 4;
  const MAX_STEPS = 80;
  const MAX_LIFELINES = 18;
  const DATA_IO_KINDS = new Set(['read', 'write', 'sql']);
  const STORE_LIFE_KINDS = new Set(['dataset', 'table']);
  const DYNAMIC_LIFELINE_ID = 'dyn:runtime';

  const CONTROL_CARD_UTILITIES = new Set([
    'IKJEFT01',
    'IKJEFT1A',
    'IKJEFT1B',
    'DFSORT',
    'SORT',
    'ICETOOL',
    'IDCAMS',
    'IEBGENER',
  ]);

  const MQ_CALL_NAMES = new Set([
    'MQPUT',
    'MQGET',
    'MQOPEN',
    'MQPUT1',
    'MQCLOSE',
    'MQCONN',
    'MQCONNX',
    'MQDISC',
    'MQINQ',
    'MQSET',
  ]);

  const VALID_DYNAMIC_KINDS = new Set([
    'dynamic_call',
    'dynamic_cics',
    'dynamic_sql',
    'cics_queue',
    'mq',
    'jcl_cond',
    'jcl_symbolic',
    'utility_control_card',
  ]);

  const MODE_LABELS = {
    jcl: 'Batch JCL Flow',
    cics: 'Online Call Chain',
    program: 'Program Flow',
  };

  const LIFE_TAG = {
    job: 'JOB',
    tran: 'TRAN',
    program: 'PGM',
    dataset: 'DATA',
    table: 'DB2',
    screen: 'MAP',
    copybook: 'CPY',
    dynamic: 'DYN',
  };

  const EXPORT_PALETTES = {
    dark: {
      bg: '#303446',
      card: '#292c3c',
      cardStroke: 'rgba(198,208,245,0.22)',
      stem: 'rgba(198,208,245,0.25)',
      text: '#c6d0f5',
      sub: '#a5adce',
      numBg: '#414559',
      numText: '#c6d0f5',
      job: '#ca9ee6',
      tran: '#a6d189',
      program: '#8caaee',
      dataset: '#ef9f76',
      table: '#e5c890',
      screen: '#81c8be',
      copybook: '#babbf1',
      dynamic: '#f59e0b',
      dynamicFill: 'rgba(245,158,11,0.12)',
      dynamicText: '#fde68a',
      dynamicStem: 'rgba(245,158,11,0.45)',
      exec: '#ca9ee6',
      call: '#8caaee',
      read: '#81c8be',
      write: '#ef9f76',
      sql: '#e5c890',
      copy: '#babbf1',
      hi: '#babbf1',
    },
    light: {
      bg: '#ffffff',
      card: '#f8fafc',
      cardStroke: 'rgba(15,23,42,0.20)',
      stem: 'rgba(15,23,42,0.22)',
      text: '#1e293b',
      sub: '#475569',
      numBg: '#e2e8f0',
      numText: '#1e293b',
      job: '#6d28d9',
      tran: '#166534',
      program: '#1e40af',
      dataset: '#b45309',
      table: '#a16207',
      screen: '#0f766e',
      copybook: '#4338ca',
      dynamic: '#b45309',
      dynamicFill: '#fffbeb',
      dynamicText: '#92400e',
      dynamicStem: 'rgba(180,83,9,0.40)',
      exec: '#6d28d9',
      call: '#1e40af',
      read: '#0f766e',
      write: '#b45309',
      sql: '#a16207',
      copy: '#4338ca',
      hi: '#585a8a',
    },
  };

  // ---------- Path & Classification Helpers ----------
  function normalizePath(raw) {
    let p = String(raw || '').trim();
    if (!p) return '';
    if (p.startsWith('f:') || p.startsWith('m:')) p = p.slice(2);
    p = p.replace(/\\/g, '/');
    while (p.startsWith('./')) p = p.slice(2);
    return p;
  }

  function stemOf(path) {
    const base = normalizePath(path).split('/').pop() || '';
    const dot = base.lastIndexOf('.');
    return (dot > 0 ? base.slice(0, dot) : base).toUpperCase();
  }

  function isJclFile(fileMeta, path, langHint, kindHint) {
    const k = String(kindHint || fileMeta?.kind || '').toLowerCase();
    const l = String(langHint || fileMeta?.l || '').toUpperCase();
    if (k === 'job' || k === 'proc' || l === 'JCL') return true;
    return /\.(jcl|proc|prc|cntl)$/i.test(normalizePath(path));
  }

  function isScreenFile(fileMeta, path, langHint, kindHint) {
    const k = String(kindHint || fileMeta?.kind || '').toLowerCase();
    const l = String(langHint || fileMeta?.l || '').toUpperCase();
    if (k === 'screen' || k === 'bms' || k === 'mfs' || l === 'BMS' || l === 'MFS') return true;
    return /\.(bms|mfs)$/i.test(normalizePath(path));
  }

  function isTableKind(kindStr) {
    const k = String(kindStr || '').toLowerCase();
    return k.includes('table') || k.includes('db2') || k.includes('sql') || k.includes('ims') || k.includes('segment');
  }

  function classifyAccess(accessRaw, kindRaw) {
    const up = String(accessRaw || '').trim().toUpperCase();
    const isTable = isTableKind(kindRaw) || /\b(SELECT|INSERT|UPDATE|DELETE|MERGE|FETCH|OPEN|DECLARE)\b/.test(up);
    const hasWrite = /\b(WRITE|REWRITE|INSERT|UPDATE|DELETE|MERGE|CREATE|OUTPUT|EXTEND|ISRT|REPL|DLET|LOAD)\b/.test(up)
      || (/^[CRUD]+$/.test(up) && /[CUD]/.test(up));
    const hasRead = /\b(READ|SELECT|FETCH|INPUT|START|GU|GN|GNP|GHU|GHN|UNLOAD)\b/.test(up)
      || (/^[CRUD]+$/.test(up) && up.includes('R'));

    let verb = '';
    if (/\bINSERT\b/.test(up)) verb = 'INSERT';
    else if (/\bUPDATE\b/.test(up)) verb = 'UPDATE';
    else if (/\bDELETE\b/.test(up)) verb = 'DELETE';
    else if (/\bMERGE\b/.test(up)) verb = 'MERGE';
    else if (/\bSELECT\b/.test(up) || /\bFETCH\b/.test(up)) verb = 'SELECT';
    else if (/\bREWRITE\b/.test(up)) verb = 'REWRITE';
    else if (/\bWRITE\b/.test(up) || /\bOUTPUT\b/.test(up) || /\bCREATE\b/.test(up)) verb = 'WRITE';
    else if (/\bISRT\b/.test(up)) verb = 'ISRT';
    else if (/\bREPL\b/.test(up)) verb = 'REPL';
    else if (/\bDLET\b/.test(up)) verb = 'DLET';
    else if (/\bREAD\b/.test(up) || /\bINPUT\b/.test(up)) verb = 'READ';
    else if (isTable) verb = hasWrite ? 'UPDATE' : 'SELECT';
    else verb = hasWrite ? 'WRITE' : 'READ';

    return {
      isTable,
      isWrite: hasWrite,
      isRead: hasRead || !hasWrite,
      stepKind: isTable ? 'sql' : (hasWrite ? 'write' : 'read'),
      verb,
    };
  }

  function dispDirection(coded, effective, letters) {
    const l = String(letters || '').toUpperCase();
    const hasCud = /[CUD]/.test(l);
    const hasR = l.includes('R');
    if (hasCud && hasR) return { read: true, write: true };
    if (hasCud) return { read: false, write: true };
    if (hasR) return { read: true, write: false };
    const dispUp = String(coded || effective || '').toUpperCase();
    if (/\b(NEW|MOD)\b/.test(dispUp) || /\bCATLG\b/.test(dispUp)) {
      return { read: false, write: true };
    }
    return { read: true, write: false };
  }

  function stripFlowPrefix(id) {
    return String(id || '').replace(/^(all\.)?(job|chain|tran|prog)\./i, '');
  }

  function parseFlowStepNote(note) {
    const txt = String(note || '').trim();
    const m = /^Step\s+([A-Z0-9@#$_-]+)(?:\s+runs\s+([A-Z0-9@#$_-]+))?/i.exec(txt);
    if (m) {
      return {
        isStep: true,
        stepName: m[1].toUpperCase(),
        pgmName: m[2] ? m[2].toUpperCase() : '',
      };
    }
    const mc = /^([A-Z0-9@#$_-]+),\s+called\s+by\s+([A-Z0-9@#$_-]+)/i.exec(txt);
    if (mc) {
      return {
        isCallee: true,
        calleeName: mc[1].toUpperCase(),
        callerName: mc[2].toUpperCase(),
      };
    }
    return { isStep: false, isCallee: false };
  }

  // ---------- Graph Indexing ----------
  function buildIndex(G) {
    const graph = G && typeof G === 'object' ? G : {};
    const filesByPath = new Map();
    const filesByName = new Map();
    for (const f of Array.isArray(graph.files) ? graph.files : []) {
      if (!f || !f.p) continue;
      const p = normalizePath(f.p);
      filesByPath.set(p, f);
      const keys = new Set();
      if (f.name) keys.add(String(f.name).toUpperCase());
      const st = stemOf(p);
      if (st) keys.add(st);
      for (const k of keys) {
        if (!filesByName.has(k)) filesByName.set(k, []);
        filesByName.get(k).push(f);
      }
    }

    const codeByPath = new Map();
    for (const [rawPath, entry] of Object.entries(graph.code || {})) {
      const p = normalizePath(rawPath);
      if (p && entry) codeByPath.set(p, entry);
    }

    const storeLayoutByName = new Map();
    const storeKindByName = new Map();
    const setStoreMeta = (name, kind, path) => {
      const up = String(name || '').trim().toUpperCase();
      if (!up) return;
      if (kind && !storeKindByName.has(up)) {
        storeKindByName.set(up, isTableKind(kind) ? 'table' : 'dataset');
      }
      const norm = normalizePath(path);
      if (norm && !storeLayoutByName.has(up)) {
        storeLayoutByName.set(up, norm);
      }
    };

    for (const d of Array.isArray(graph.datasets) ? graph.datasets : []) {
      if (!d || !d.name) continue;
      const layoutPath = d.layouts?.[0]?.source?.path || '';
      setStoreMeta(d.name, d.kind || 'dataset', layoutPath);
    }
    for (const dr of Array.isArray(graph.devres) ? graph.devres : []) {
      if (!dr || !dr.name) continue;
      setStoreMeta(dr.name, dr.kind || 'table', dr.file || '');
    }

    const crud = graph.crud || {};
    const crudStores = Array.isArray(crud.stores) ? crud.stores : [];
    const crudMembers = Array.isArray(crud.members) ? crud.members : [];
    const crudDisp = Array.isArray(crud.disp) ? crud.disp : [];
    const crudSteps = Array.isArray(crud.steps) ? crud.steps : [];
    const crudCells = Array.isArray(crud.cells) ? crud.cells : [];

    for (const st of crudStores) {
      if (!st || !st.name) continue;
      const refPath = typeof st.ref === 'string' && st.ref.startsWith('f:') ? st.ref.slice(2) : '';
      setStoreMeta(st.name, st.kind || 'dataset', refPath);
    }

    const lineage = graph.lineage || {};
    const lineageStores = Array.isArray(lineage.stores) ? lineage.stores : [];
    const lineageEdges = Array.isArray(lineage.edges) ? lineage.edges : [];
    for (const st of lineageStores) {
      if (!st || !st.name) continue;
      const refPath = typeof st.ref === 'string' && st.ref.startsWith('f:') ? st.ref.slice(2) : '';
      setStoreMeta(st.name, st.kind || 'dataset', refPath);
    }

    for (const f of Array.isArray(graph.files) ? graph.files : []) {
      if (!f || !f.p) continue;
      const k = String(f.kind || '').toLowerCase();
      if (k === 'ddl' || k === 'dbd' || k === 'copybook') {
        const up = String(f.name || stemOf(f.p)).toUpperCase();
        if (up && !storeLayoutByName.has(up)) {
          storeLayoutByName.set(up, normalizePath(f.p));
        }
      }
    }

    // Deduplicate flows (prefer longer step list if both job.* and all.job.* exist)
    const rawFlows = [
      ...(Array.isArray(graph.flows) ? graph.flows : []),
      ...(Array.isArray(graph.more_flows) ? graph.more_flows : []),
    ];
    const flowById = new Map();
    for (const fl of rawFlows) {
      if (!fl || !fl.id) continue;
      const prev = flowById.get(fl.id);
      if (!prev || (fl.steps?.length || 0) > (prev.steps?.length || 0)) {
        flowById.set(fl.id, fl);
      }
    }

    return {
      graph,
      filesByPath,
      filesByName,
      codeByPath,
      storeLayoutByName,
      storeKindByName,
      crudStores,
      crudMembers,
      crudDisp,
      crudSteps,
      crudCells,
      lineageStores,
      lineageEdges,
      routes: Array.isArray(graph.routes) ? graph.routes : [],
      screens: Array.isArray(graph.screens) ? graph.screens : [],
      links: Array.isArray(graph.links) ? graph.links : [],
      nodes: Array.isArray(graph.nodes) ? graph.nodes : [],
      allFlows: [...flowById.values()],
      runtime: graph.runtime && graph.runtime.hasStats ? graph.runtime : null,
    };
  }

  function resolveFileByName(idx, name, preferKind) {
    const up = String(name || '').trim().toUpperCase();
    if (!up) return null;
    const list = idx.filesByName.get(up) || [];
    if (!list.length) return null;
    if (preferKind) {
      const exact = list.find((f) => String(f.kind || '').toLowerCase() === preferKind);
      if (exact) return exact;
    }
    return list[0];
  }

  function findCsdForTran(idx, tranCode) {
    const up = String(tranCode || '').trim().toUpperCase();
    if (!up) return '';
    for (const f of idx.filesByPath.values()) {
      const k = String(f.kind || '').toLowerCase();
      const l = String(f.l || '').toUpperCase();
      if (k === 'csd' || l === 'CSD' || /\.csd$/i.test(f.p)) {
        return normalizePath(f.p);
      }
    }
    return '';
  }

  // ---------- Flow Catalog & Auto-Selection ----------
  function buildFlowCatalog(idx, opts) {
    const items = [];
    const byId = new Map();
    const jclByKey = new Map();

    const addItem = (item) => {
      if (!item || !item.id || byId.has(item.id)) return;
      byId.set(item.id, item);
      items.push(item);
    };

    // 1. Batch JCL Job flows from G.flows + G.more_flows
    const batchFlowsByJob = new Map();
    for (const fl of idx.allFlows) {
      if (!/^(all\.)?job\./i.test(fl.id)) continue;
      const steps = Array.isArray(fl.steps) ? fl.steps : [];
      const aboutPath = normalizePath(fl.about || '');
      const firstRef = steps[0]?.ref?.startsWith('f:') ? normalizePath(steps[0].ref.slice(2)) : '';
      const jclPath = aboutPath || (isJclFile(idx.filesByPath.get(firstRef), firstRef) ? firstRef : '');
      const jobName = (jclPath ? stemOf(jclPath) : stripFlowPrefix(fl.id)).toUpperCase();
      const dedupeKey = jclPath || jobName;
      const prev = batchFlowsByJob.get(dedupeKey);
      if (!prev || steps.length > (prev.flowObj.steps?.length || 0)) {
        batchFlowsByJob.set(dedupeKey, {
          id: fl.id.replace(/^all\./i, ''),
          label: `Batch · ${jobName}`,
          mode: 'jcl',
          jobName,
          jclPath,
          flowObj: fl,
        });
      }
    }
    for (const entry of batchFlowsByJob.values()) {
      addItem(entry);
      jclByKey.set(entry.jclPath || entry.jobName, entry);
      jclByKey.set(entry.jobName, entry);
    }

    // 2. Any JCL jobs in G.crud.steps not already covered by G.flows
    for (const st of idx.crudSteps) {
      const mem = idx.crudMembers[st.member];
      if (!mem) continue;
      const jclPath = normalizePath(mem.ref || '');
      const jobName = String(st.job || mem.name || stemOf(jclPath)).toUpperCase();
      if (!jobName || jclByKey.has(jclPath) || jclByKey.has(jobName)) continue;
      const item = {
        id: `job.${jobName}`,
        label: `Batch · ${jobName}`,
        mode: 'jcl',
        jobName,
        jclPath,
        flowObj: null,
      };
      addItem(item);
      jclByKey.set(jclPath || jobName, item);
      jclByKey.set(jobName, item);
    }

    // 3. Any JCL files in G.files not yet in catalog
    for (const [p, f] of idx.filesByPath.entries()) {
      if (String(f.kind || '').toLowerCase() !== 'job') continue;
      const jobName = String(f.name || stemOf(p)).toUpperCase();
      if (jclByKey.has(p) || jclByKey.has(jobName)) continue;
      const item = {
        id: `job.${jobName}`,
        label: `Batch · ${jobName}`,
        mode: 'jcl',
        jobName,
        jclPath: p,
        flowObj: null,
      };
      addItem(item);
      jclByKey.set(p, item);
      jclByKey.set(jobName, item);
    }

    // 4. Online Transactions from G.routes (+ IMS screens)
    const screenByFile = new Map();
    for (const sc of idx.screens) {
      if (sc && sc.file) screenByFile.set(normalizePath(sc.file), sc);
    }
    const tranSeen = new Set();
    for (const r of idx.routes) {
      if (!r) continue;
      const tranCode = String(r.p || r.name || '').trim().toUpperCase();
      const entryPath = normalizePath(r.f || '');
      if (!tranCode && !entryPath) continue;
      const key = tranCode || entryPath;
      if (tranSeen.has(key)) continue;
      tranSeen.add(key);
      const entryFile = idx.filesByPath.get(entryPath);
      const entryName = String(entryFile?.name || stemOf(entryPath) || tranCode).toUpperCase();
      const sc = screenByFile.get(entryPath) || null;
      const isIms = String(r.m || '').toUpperCase().includes('IMS') || (sc?.tags || []).includes('IMS');
      addItem({
        id: `tran.${tranCode || entryName}`,
        label: `${isIms ? 'IMS' : 'CICS'} · ${tranCode || entryName} → ${entryName}`,
        mode: 'cics',
        tranCode: tranCode || entryName,
        tranKind: isIms ? 'IMS' : 'CICS',
        entryPath,
        entryName,
        routeLine: Number(r.l) || 0,
        csdPath: findCsdForTran(idx, tranCode),
        screenObj: sc,
      });
    }
    for (const sc of idx.screens) {
      if (!sc || !sc.file) continue;
      const entryPath = normalizePath(sc.file);
      const code = String(sc.url || sc.name || stemOf(entryPath)).trim().toUpperCase();
      if (!code || tranSeen.has(code)) continue;
      if (!(sc.tags || []).includes('IMS') && idx.routes.some((r) => normalizePath(r.f) === entryPath)) continue;
      tranSeen.add(code);
      const entryFile = idx.filesByPath.get(entryPath);
      const entryName = String(entryFile?.name || stemOf(entryPath)).toUpperCase();
      const isIms = (sc.tags || []).includes('IMS');
      addItem({
        id: `tran.${code}`,
        label: `${isIms ? 'IMS' : 'Screen'} · ${code} → ${entryName}`,
        mode: 'cics',
        tranCode: code,
        tranKind: isIms ? 'IMS' : 'CICS',
        entryPath,
        entryName,
        routeLine: 0,
        csdPath: '',
        screenObj: sc,
      });
    }

    // 5. Active Program Flow (when requested by opts.path / opts.name / opts.flowId)
    const ensureProgramFlow = (rawPath, rawName) => {
      let progPath = normalizePath(rawPath || '');
      let fMeta = progPath ? idx.filesByPath.get(progPath) : null;
      if (!progPath && rawName) {
        fMeta = resolveFileByName(idx, rawName, 'program') || resolveFileByName(idx, rawName);
        if (fMeta) progPath = normalizePath(fMeta.p);
      }
      if (!progPath && !rawName) return null;
      if (isJclFile(fMeta, progPath, opts?.language, opts?.kind)) return null;
      const progName = String(fMeta?.name || rawName || stemOf(progPath)).toUpperCase();
      const id = `prog.${progPath || progName}`;
      if (!byId.has(id)) {
        addItem({
          id,
          label: `Program · ${progName} (Call Chain)`,
          mode: 'program',
          progPath,
          progName,
        });
      }
      return byId.get(id);
    };

    if (opts?.flowId && String(opts.flowId).startsWith('prog.')) {
      const rest = String(opts.flowId).slice(5);
      ensureProgramFlow(rest, stemOf(rest) || rest);
    }
    if (opts?.path || (opts?.name && !opts?.job && !opts?.tran && !opts?.store)) {
      ensureProgramFlow(opts.path, opts.name);
    }

    // Supplement with top programs from G.code / G.files so switcher always has entries
    if (items.length < 5) {
      const progCandidates = [];
      for (const [p, f] of idx.filesByPath.entries()) {
        if (String(f.kind || '').toLowerCase() !== 'program') continue;
        const code = idx.codeByPath.get(p);
        const weight = (code?.calls?.length || 0) * 3 + (code?.data?.length || 0);
        progCandidates.push({ p, f, weight });
      }
      for (const [p, code] of idx.codeByPath.entries()) {
        if (idx.filesByPath.has(p)) continue;
        const weight = (code?.calls?.length || 0) * 3 + (code?.data?.length || 0);
        progCandidates.push({ p, f: null, weight });
      }
      progCandidates.sort((a, b) => b.weight - a.weight || a.p.localeCompare(b.p));
      for (const c of progCandidates.slice(0, 12)) {
        ensureProgramFlow(c.p, c.f?.name || stemOf(c.p));
      }
    }

    return { items, byId, ensureProgramFlow };
  }

  function findJclTouchingStore(idx, catalog, storeRaw) {
    const wanted = String(storeRaw || '').trim().toUpperCase();
    if (!wanted) return null;
    const matchStore = (name, ref) => {
      const nUp = String(name || '').toUpperCase();
      const rStr = String(ref || '');
      return nUp === wanted || rStr.toUpperCase() === wanted
        || (wanted.startsWith('S:') && idx.lineageStores[Number(wanted.slice(2))]?.name?.toUpperCase() === nUp);
    };

    const jclItems = catalog.items.filter((x) => x.mode === 'jcl');
    const byPath = new Map(jclItems.filter((x) => x.jclPath).map((x) => [x.jclPath, x]));
    const byName = new Map(jclItems.map((x) => [x.jobName.toUpperCase(), x]));

    // Resolve s:<idx> from lineage stores if passed
    let resolvedStoreName = wanted;
    if (/^S:\d+$/.test(wanted)) {
      const st = idx.lineageStores[Number(wanted.slice(2))];
      if (st?.name) resolvedStoreName = String(st.name).toUpperCase();
    }

    const matchesName = (n, ref) => {
      const up = String(n || '').toUpperCase();
      return up === resolvedStoreName || up === wanted || matchStore(n, ref);
    };

    // 1. Check G.crud.steps
    for (const st of idx.crudSteps) {
      const mem = idx.crudMembers[st.member];
      if (!mem) continue;
      const hit = (st.cells || []).some((c) => {
        const store = idx.crudStores[c.store];
        return store && matchesName(store.name, store.ref);
      });
      if (!hit) continue;
      const found = byPath.get(normalizePath(mem.ref || '')) || byName.get(String(st.job || mem.name || '').toUpperCase());
      if (found) return found;
    }

    // 2. Check G.crud.disp
    for (const d of idx.crudDisp) {
      if (!Array.isArray(d) || d.length < 2) continue;
      const mem = idx.crudMembers[d[0]];
      const store = idx.crudStores[d[1]];
      if (!mem || !store || !matchesName(store.name, store.ref)) continue;
      const found = byPath.get(normalizePath(mem.ref || '')) || byName.get(String(mem.name || '').toUpperCase());
      if (found) return found;
    }

    // 3. Check G.lineage.edges
    for (const e of idx.lineageEdges) {
      const sStore = idx.lineageStores[e.s];
      const tStore = idx.lineageStores[e.t];
      const hit = (sStore && matchesName(sStore.name, sStore.ref))
        || (tStore && matchesName(tStore.name, tStore.ref));
      if (!hit) continue;
      const found = byPath.get(normalizePath(e.jf || '')) || byName.get(String(e.j || '').toUpperCase());
      if (found) return found;
    }

    // 4. Check G.datasets readers/writers or G.flows notes
    for (const flItem of jclItems) {
      const steps = flItem.flowObj?.steps || [];
      if (steps.some((s) => String(s.note || '').toUpperCase().includes(resolvedStoreName))) {
        return flItem;
      }
    }

    // 5. Fallback: find a program touching the store
    for (const [p, code] of idx.codeByPath.entries()) {
      const hit = (code.data || []).some((d) => {
        const nm = Array.isArray(d) ? d[0] : d?.name;
        return matchesName(nm, '');
      });
      if (hit) return catalog.ensureProgramFlow(p, stemOf(p));
    }

    return null;
  }

  function findJclRunningProgram(idx, catalog, progPath, progName) {
    const norm = normalizePath(progPath);
    const fid = norm ? 'f:' + norm : '';
    const nameUp = String(progName || stemOf(norm)).toUpperCase();
    const jclItems = catalog.items.filter((x) => x.mode === 'jcl');

    for (const item of jclItems) {
      const steps = item.flowObj?.steps || [];
      if (steps.some((st) => (fid && st.ref === fid) || (nameUp && parseFlowStepNote(st.note).pgmName === nameUp))) {
        return item;
      }
    }
    const byPath = new Map(jclItems.filter((x) => x.jclPath).map((x) => [x.jclPath, x]));
    const byName = new Map(jclItems.map((x) => [x.jobName.toUpperCase(), x]));
    for (const st of idx.crudSteps) {
      const hit = (fid && st.program_ref === fid)
        || (nameUp && String(st.program || '').toUpperCase() === nameUp);
      if (!hit) continue;
      const mem = idx.crudMembers[st.member];
      const found = (mem && byPath.get(normalizePath(mem.ref || '')))
        || byName.get(String(st.job || mem?.name || '').toUpperCase());
      if (found) return found;
    }
    for (const e of idx.lineageEdges) {
      const hit = (fid && e.pf === fid) || (nameUp && String(e.p || '').toUpperCase() === nameUp);
      if (!hit) continue;
      const found = byPath.get(normalizePath(e.jf || '')) || byName.get(String(e.j || '').toUpperCase());
      if (found) return found;
    }
    return null;
  }

  function selectFlow(idx, catalog, opts) {
    const o = opts && typeof opts === 'object' ? opts : {};

    // Explicit switcher selection
    if (o.flowId && catalog.byId.has(o.flowId)) {
      return catalog.byId.get(o.flowId);
    }

    // Explicit job
    if (o.job) {
      const raw = String(o.job).trim();
      const slug = stripFlowPrefix(raw).toUpperCase();
      const normP = normalizePath(o.path || '');
      const found = catalog.items.find((it) => it.mode === 'jcl' && (
        it.id === raw
        || it.id.toUpperCase() === raw.toUpperCase()
        || it.jobName.toUpperCase() === slug
        || (normP && it.jclPath === normP)
      ));
      if (found) return found;
      if (normP || slug) {
        const synth = {
          id: `job.${slug || stemOf(normP)}`,
          label: `Batch · ${slug || stemOf(normP)}`,
          mode: 'jcl',
          jobName: slug || stemOf(normP),
          jclPath: normP,
          flowObj: null,
        };
        catalog.byId.set(synth.id, synth);
        catalog.items.unshift(synth);
        return synth;
      }
    }

    // Explicit transaction
    if (o.tran) {
      const raw = String(o.tran).trim();
      const slug = stripFlowPrefix(raw).toUpperCase();
      const normP = normalizePath(o.path || '');
      const found = catalog.items.find((it) => it.mode === 'cics' && (
        it.id === raw
        || it.id.toUpperCase() === raw.toUpperCase()
        || it.tranCode.toUpperCase() === slug
        || (normP && it.entryPath === normP)
      ));
      if (found) return found;
      if (normP) {
        const progName = stemOf(normP) || slug;
        const synth = {
          id: `tran.${slug || progName}`,
          label: `CICS · ${slug || progName} → ${progName}`,
          mode: 'cics',
          tranCode: slug || progName,
          tranKind: 'CICS',
          entryPath: normP,
          entryName: progName,
          routeLine: 0,
          csdPath: findCsdForTran(idx, slug),
          screenObj: null,
        };
        catalog.byId.set(synth.id, synth);
        catalog.items.unshift(synth);
        return synth;
      }
    }

    // Explicit store / dataset
    if (o.store) {
      const found = findJclTouchingStore(idx, catalog, o.store);
      if (found) return found;
      if (o.name) {
        const byName = findJclTouchingStore(idx, catalog, o.name);
        if (byName) return byName;
      }
    }

    // File path or entity name auto-pick
    const normPath = normalizePath(o.path || '');
    const fileMeta = normPath ? idx.filesByPath.get(normPath) : null;
    const kindHint = String(o.kind || fileMeta?.kind || '').toLowerCase();

    if (kindHint === 'dataset' || kindHint === 'table' || kindHint === 'store') {
      const hit = findJclTouchingStore(idx, catalog, o.name || normPath);
      if (hit) return hit;
    }

    if (isJclFile(fileMeta, normPath, o.language, o.kind)) {
      const jName = String(fileMeta?.name || o.name || stemOf(normPath)).toUpperCase();
      const found = catalog.items.find((it) => it.mode === 'jcl' && (
        (normPath && it.jclPath === normPath) || (jName && it.jobName.toUpperCase() === jName)
      ));
      if (found) return found;
      const synth = {
        id: `job.${jName || 'JCL'}`,
        label: `Batch · ${jName || 'JCL'}`,
        mode: 'jcl',
        jobName: jName || 'JCL',
        jclPath: normPath,
        flowObj: null,
      };
      catalog.byId.set(synth.id, synth);
      catalog.items.unshift(synth);
      return synth;
    }

    if (isScreenFile(fileMeta, normPath, o.language, o.kind)) {
      const sName = String(fileMeta?.name || o.name || stemOf(normPath)).toUpperCase();
      const found = catalog.items.find((it) => it.mode === 'cics' && (
        it.screenObj?.map?.toUpperCase() === sName
        || it.screenObj?.name?.toUpperCase() === sName
        || it.entryPath === normPath
      ));
      if (found) return found;
    }

    if (normPath || o.name) {
      const targetName = String(fileMeta?.name || o.name || stemOf(normPath)).toUpperCase();
      const resolvedPath = normPath || normalizePath(resolveFileByName(idx, targetName, 'program')?.p || '');
      // 1. If part of a batch JCL job, pick that job (program call-chain remains in switcher!)
      const batchHit = findJclRunningProgram(idx, catalog, resolvedPath, targetName);
      if (batchHit) return batchHit;
      // 2. If entry program of a CICS/IMS transaction, pick that transaction
      const tranHit = catalog.items.find((it) => it.mode === 'cics' && (
        (resolvedPath && it.entryPath === resolvedPath) || (targetName && it.entryName === targetName)
      ));
      if (tranHit) return tranHit;
      // 3. Otherwise open its Program Call Chain
      const progHit = catalog.ensureProgramFlow(resolvedPath, targetName);
      if (progHit) return progHit;
    }

    return catalog.items[0] || null;
  }

  // ---------- Lifeline & Step Collector ----------
  function createSequenceCollector() {
    const lifelines = [];
    const lifeMap = new Map();
    const steps = [];
    let truncated = false;

    function ensureLifeline(id, label, sublabel, kind, path) {
      if (lifeMap.has(id)) {
        const existing = lifeMap.get(id);
        if (!existing.path && path) existing.path = normalizePath(path);
        return existing;
      }
      if (lifelines.length >= MAX_LIFELINES) {
        truncated = true;
        return null;
      }
      const entry = {
        id,
        label: String(label || id),
        sublabel: String(sublabel || ''),
        kind: kind || 'program',
        path: normalizePath(path || ''),
      };
      lifelines.push(entry);
      lifeMap.set(id, entry);
      return entry;
    }

    function ensureDynamicLifeline() {
      if (lifeMap.has(DYNAMIC_LIFELINE_ID)) {
        return lifeMap.get(DYNAMIC_LIFELINE_ID);
      }
      const entry = {
        id: DYNAMIC_LIFELINE_ID,
        label: 'Runtime / Dynamic',
        sublabel: 'Unresolved statically',
        kind: 'dynamic',
        path: '',
      };
      lifelines.push(entry);
      lifeMap.set(DYNAMIC_LIFELINE_ID, entry);
      return entry;
    }

    function finalizeDynamicLifeline() {
      const idxPos = lifelines.findIndex((l) => l.id === DYNAMIC_LIFELINE_ID);
      if (idxPos < 0) return;
      const hasDynStep = steps.some((s) => s.toId === DYNAMIC_LIFELINE_ID || s.fromId === DYNAMIC_LIFELINE_ID);
      if (!hasDynStep) {
        lifelines.splice(idxPos, 1);
        lifeMap.delete(DYNAMIC_LIFELINE_ID);
        return;
      }
      if (idxPos !== lifelines.length - 1) {
        const [entry] = lifelines.splice(idxPos, 1);
        lifelines.push(entry);
      }
    }

    function addStep(spec) {
      if (steps.length >= MAX_STEPS) {
        truncated = true;
        return null;
      }
      if (!spec.fromId || !spec.toId || !lifeMap.has(spec.fromId) || !lifeMap.has(spec.toId)) {
        return null;
      }
      const stepRec = {
        index: steps.length + 1,
        fromId: spec.fromId,
        toId: spec.toId,
        label: String(spec.label || ''),
        detail: String(spec.detail || spec.label || ''),
        kind: spec.kind || 'call',
        leftPath: normalizePath(spec.leftPath || ''),
        rightPath: normalizePath(spec.rightPath || ''),
        target: String(spec.target || ''),
        leftLine: Math.max(0, Math.floor(Number(spec.leftLine) || 0)),
        rightLine: Math.max(0, Math.floor(Number(spec.rightLine) || 0)),
      };
      if (spec.dynamicKind) stepRec.dynamicKind = String(spec.dynamicKind);
      if (Array.isArray(spec.observedTargets) && spec.observedTargets.length) {
        stepRec.observedTargets = [...spec.observedTargets];
      }
      steps.push(stepRec);
      return stepRec;
    }

    return {
      lifelines,
      lifeMap,
      steps,
      ensureLifeline,
      ensureDynamicLifeline,
      finalizeDynamicLifeline,
      addStep,
      isTruncated: () => truncated,
    };
  }

  // ---------- Dynamic / Runtime Boundary Helpers ----------
  function normalizeDynamicKind(raw) {
    const k = String(raw || '').trim().toLowerCase().replace(/[\s-]+/g, '_');
    return VALID_DYNAMIC_KINDS.has(k) ? k : 'dynamic_call';
  }

  function formatDynamicLabel(kind, target) {
    const k = normalizeDynamicKind(kind);
    const t = String(target || '').trim();
    const tUp = t.toUpperCase();
    if (k === 'dynamic_call') return t ? `⚡ Dynamic CALL ${t}` : '⚡ Dynamic CALL';
    if (k === 'dynamic_cics') return t ? `⚡ Dynamic CICS ${t}` : '⚡ Dynamic CICS transfer';
    if (k === 'dynamic_sql') return t && tUp !== 'SQL' ? `⚡ Dynamic SQL ${t}` : '⚡ Dynamic SQL';
    if (k === 'cics_queue') return t && tUp !== 'TS' && tUp !== 'TD' && tUp !== 'TSQ/TDQ' ? `⚡ CICS TSQ/TDQ ${t}` : '⚡ CICS TSQ/TDQ';
    if (k === 'mq') return t ? `⚡ ${t}` : '⚡ IBM MQ';
    if (k === 'jcl_cond') {
      if (!t || tUp === 'COND' || tUp === 'IF') return '⚡ COND= conditional step';
      if (/^(COND\s*=|IF\b)/i.test(t)) return `⚡ ${t}`;
      return `⚡ COND= ${t}`;
    }
    if (k === 'jcl_symbolic') {
      const sym = t ? (t.startsWith('&') ? t : `&${t}`) : '&SYM';
      return `⚡ Symbolic ${sym}`;
    }
    if (k === 'utility_control_card') return t ? `⚡ ${t} · SYSIN/SYSTSIN` : '⚡ Utility · SYSIN/SYSTSIN';
    return t ? `⚡ ${t}` : '⚡ Runtime boundary';
  }

  function defaultDynamicDetail(kind, target) {
    const k = normalizeDynamicKind(kind);
    const t = String(target || '').trim();
    if (k === 'dynamic_call') return `Dynamic CALL resolved at runtime${t ? ` (${t})` : ''}`;
    if (k === 'dynamic_cics') return `Dynamic CICS transfer resolved at runtime${t ? ` (${t})` : ''}`;
    if (k === 'dynamic_sql') return 'Dynamic SQL built at runtime';
    if (k === 'cics_queue') return `CICS runtime queue (TSQ/TDQ)${t ? ` · ${t}` : ''}`;
    if (k === 'mq') return `IBM MQ runtime messaging boundary${t ? ` (${t})` : ''}`;
    if (k === 'jcl_cond') return `Conditional JCL execution (COND=/IF)${t ? ` · ${t}` : ''}`;
    if (k === 'jcl_symbolic') return `JCL symbolic parameter substituted at submit time${t ? ` (${t})` : ''}`;
    if (k === 'utility_control_card') return `${t || 'Utility'} driven by SYSIN/SYSTSIN runtime control cards`;
    return 'Runtime / dynamic indirection boundary';
  }

  function classifyStaticCallDynamic(callRec) {
    if (!callRec || callRec.path) return null;
    const name = String(callRec.name || '').trim().toUpperCase();
    const via = String(callRec.via || '').trim().toUpperCase();
    if (!name) return null;
    if (MQ_CALL_NAMES.has(name)) {
      return {
        kind: 'mq',
        target: name,
        line: callRec.firstLine || 0,
        detail: `IBM MQ runtime messaging boundary (${name})`,
      };
    }
    const looksLikeVar = /^(WS|LS|WK)-/i.test(name);
    const viaDynamic = /DYNAMIC|DYN/.test(via);
    if (looksLikeVar || viaDynamic) {
      const isCics = /CICS|LINK|XCTL/.test(via);
      return {
        kind: isCics ? 'dynamic_cics' : 'dynamic_call',
        target: name,
        line: callRec.firstLine || 0,
        detail: isCics
          ? `Dynamic CICS transfer resolved at runtime (${name})`
          : `Dynamic CALL resolved at runtime (${name})`,
      };
    }
    return null;
  }

  function classifyStaticDataDynamic(name, kindRaw, accessRaw, firstLine) {
    const k = String(kindRaw || '').trim().toLowerCase();
    const accUp = String(accessRaw || '').trim().toUpperCase();
    const nUp = String(name || '').trim().toUpperCase();
    if (/^(tsq|tdq|cics[_-]?queue|cics[_-]?tsq|cics[_-]?tdq|queue)$/.test(k)
      || /\b(WRITEQ|READQ|DELETEQ)\b/.test(accUp)) {
      return {
        kind: 'cics_queue',
        target: nUp || 'TSQ/TDQ',
        line: firstLine || 0,
        detail: `CICS runtime queue (TSQ/TDQ) · ${nUp || 'QUEUE'}`,
      };
    }
    if (/^(mq|mq[_-]?queue|ibm[_-]?mq)$/.test(k)
      || /\b(MQPUT|MQGET|MQOPEN|MQPUT1)\b/.test(accUp)) {
      return {
        kind: 'mq',
        target: nUp || 'MQ',
        line: firstLine || 0,
        detail: `IBM MQ runtime messaging boundary · ${nUp || 'MQ'}`,
      };
    }
    if (/dynamic[_-]?sql/.test(k) || /\b(EXECUTE\s+IMMEDIATE|PREPARE)\b/.test(accUp)) {
      return {
        kind: 'dynamic_sql',
        target: nUp || 'SQL',
        line: firstLine || 0,
        detail: `Dynamic SQL built at runtime${nUp && nUp !== 'SQL' ? ` · ${nUp}` : ''}`,
      };
    }
    return null;
  }

  function classifyHealthIssueDynamic(issue) {
    const hay = `${issue?.kind || ''} ${issue?.id || ''} ${issue?.title || ''} ${issue?.detail || ''}`;
    if (/dynamic[_\s-]?cics|cics[_\s-]?(link|xctl).*dynamic/i.test(hay)) return 'dynamic_cics';
    if (/dynamic[_\s-]?call|call[_\s-]?by[_\s-]?var|unresolved[_\s-]?dynamic/i.test(hay)) return 'dynamic_call';
    if (/dynamic[_\s-]?sql|execute\s+immediate/i.test(hay)) return 'dynamic_sql';
    if (/cics[_\s-]?(queue|tsq|tdq)|\b(tsq|tdq|writeq|readq)\b/i.test(hay)) return 'cics_queue';
    if (/\b(mqput|mqget|mqopen|mqput1|ibm\s*mq|mq[_\s-]?queue)\b/i.test(hay)) return 'mq';
    if (/jcl[_\s-]?cond|\bcond=/i.test(hay)) return 'jcl_cond';
    if (/jcl[_\s-]?symbolic/i.test(hay)) return 'jcl_symbolic';
    if (/control[_\s-]?card|utility[_\s-]?control/i.test(hay)) return 'utility_control_card';
    return '';
  }

  function getHealthDynamicsForPath(idx, filePath) {
    const norm = normalizePath(filePath);
    if (!norm) return [];
    const health = idx.graph?.health;
    const issues = health && Array.isArray(health.issues) ? health.issues : [];
    if (!issues.length) return [];
    const out = [];
    for (const issue of issues) {
      if (!issue) continue;
      if (SC && typeof SC.healthDismissed === 'function') {
        try { if (SC.healthDismissed(issue)) continue; } catch { /* ignore */ }
      }
      const dKind = classifyHealthIssueDynamic(issue);
      if (!dKind) continue;
      const locs = Array.isArray(issue.locations) && issue.locations.length
        ? issue.locations
        : (issue.file ? [{ file: issue.file, line: issue.line }] : []);
      for (const loc of locs) {
        if (!loc || normalizePath(loc.file) !== norm) continue;
        out.push({
          kind: dKind,
          target: String(loc.target || issue.target || issue.title || dKind).trim(),
          line: Math.max(0, Math.floor(Number(loc.line) || 0)),
          detail: String(issue.detail || issue.title || defaultDynamicDetail(dKind, '')).trim(),
        });
      }
    }
    return out;
  }

  function buildLiveAnalysisMap(opts, primaryPath) {
    const map = new Map();
    const put = (rawPath, analysis) => {
      if (!analysis || typeof analysis !== 'object') return;
      const p = normalizePath(rawPath);
      if (!p) return;
      if (!map.has(p)) map.set(p, analysis);
    };
    const sources = [opts?.liveAnalyses, opts?.liveAnalysisByPath];
    for (const src of sources) {
      if (!src) continue;
      if (src instanceof Map) {
        for (const [k, v] of src.entries()) put(k, v);
      } else if (typeof src === 'object') {
        for (const [k, v] of Object.entries(src)) put(k, v);
      }
    }
    if (opts?.liveAnalysis && typeof opts.liveAnalysis === 'object') {
      const p = normalizePath(primaryPath || opts.path || '');
      if (p) map.set(p, opts.liveAnalysis);
      else map.set('*', opts.liveAnalysis);
    }
    return map;
  }

  function getLiveDynamicsForPath(liveMap, filePath, allowFallback) {
    const norm = normalizePath(filePath);
    const analysis = (norm && liveMap.get(norm)) || (allowFallback ? liveMap.get('*') : null);
    if (!analysis || !Array.isArray(analysis.dynamics)) return [];
    return analysis.dynamics
      .filter((d) => d && typeof d === 'object')
      .map((d) => {
        const kind = normalizeDynamicKind(d.kind);
        const target = String(d.target || '').trim();
        const line = Math.max(0, Math.floor(Number(d.line) || 0));
        const detail = String(d.detail || '').trim() || defaultDynamicDetail(kind, target);
        const explicitPath = normalizePath(d.sourcePath || d.path || '');
        return {
          kind,
          target,
          line,
          detail,
          sourcePath: explicitPath || norm,
        };
      });
  }

  function getObservedDynamicTargets(idx, sourcePath, sourceLabel) {
    if (!idx) return [];
    const seen = new Set();
    const out = [];
    const collect = (arr) => {
      if (!Array.isArray(arr)) return;
      for (const t of arr) {
        const clean = String(t || '').trim().toUpperCase();
        if (clean && !seen.has(clean)) {
          seen.add(clean);
          out.push(clean);
        }
      }
    };
    const norm = normalizePath(sourcePath || '');
    const fileEntry = norm ? idx.filesByPath?.get(norm) : null;
    if (fileEntry?.runtime?.dynamicTargets) {
      collect(fileEntry.runtime.dynamicTargets);
    }
    const byName = idx.runtime?.byName;
    if (byName && typeof byName === 'object') {
      const keys = new Set();
      if (sourceLabel) keys.add(String(sourceLabel).trim().toUpperCase());
      if (norm) keys.add(stemOf(norm).toUpperCase());
      if (fileEntry?.name) keys.add(String(fileEntry.name).trim().toUpperCase());
      for (const k of keys) {
        if (k && byName[k]?.dynamicTargets) {
          collect(byName[k].dynamicTargets);
        }
      }
    }
    return out;
  }

  function createDynamicTracker(col, idx = null) {
    const dynamics = [];
    const byExact = new Map();
    const bySoft = new Map();

    function record(spec) {
      if (!spec || !spec.fromId || !col.lifeMap.has(spec.fromId)) return null;
      const kind = normalizeDynamicKind(spec.kind);
      const target = String(spec.target || '').trim();
      const sourcePath = normalizePath(spec.sourcePath || '');
      const sourceLabel = String(spec.sourceLabel || stemOf(sourcePath) || 'Source').trim();
      const line = Math.max(0, Math.floor(Number(spec.line) || 0));
      const observedTargets = getObservedDynamicTargets(idx, sourcePath, sourceLabel);
      const baseDetail = String(spec.detail || '').trim() || defaultDynamicDetail(kind, target);
      const detail = observedTargets.length && !baseDetail.includes('Prod targets:') && !baseDetail.includes('Observed in prod:')
        ? `${baseDetail} — Prod targets: ${observedTargets.join(', ')}`
        : baseDetail;
      const targetKey = target.toUpperCase();
      const exactKey = `${sourcePath}|${kind}|${targetKey}|${line}`;
      const softKey = `${sourcePath}|${kind}|${targetKey}`;

      if (byExact.has(exactKey)) {
        const ex = byExact.get(exactKey);
        if (spec.preferDetail && detail) {
          ex.dyn.detail = detail;
          if (ex.step) ex.step.detail = detail;
        }
        return ex.dyn;
      }

      // Merge line=0 static entry with line>0 live entry for the same target
      if (bySoft.has(softKey)) {
        const prev = bySoft.get(softKey);
        if (line > 0 && prev.dyn.line === 0) {
          prev.dyn.line = line;
          if (detail) prev.dyn.detail = detail;
          if (prev.step) {
            prev.step.leftLine = line;
            if (detail) prev.step.detail = detail;
          }
          byExact.set(exactKey, prev);
          return prev.dyn;
        }
        if (line === 0 && prev.dyn.line > 0) {
          return prev.dyn;
        }
      }

      const label = formatDynamicLabel(kind, target);
      col.ensureDynamicLifeline();
      const step = col.addStep({
        fromId: spec.fromId,
        toId: DYNAMIC_LIFELINE_ID,
        label,
        detail,
        kind: 'dynamic',
        dynamicKind: kind,
        observedTargets,
        leftPath: sourcePath,
        rightPath: '',
        target: target || kind,
        leftLine: line,
        rightLine: 0,
      });

      const dyn = {
        kind,
        target,
        sourcePath,
        sourceLabel,
        line,
        detail,
        observedTargets,
      };
      dynamics.push(dyn);
      const entry = { dyn, step };
      byExact.set(exactKey, entry);
      if (!bySoft.has(softKey)) bySoft.set(softKey, entry);
      return dyn;
    }

    return { dynamics, record };
  }

  // ---------- Program Code Event Helpers ----------
  function getProgramCalls(idx, progPath) {
    const norm = normalizePath(progPath);
    if (!norm) return [];
    const code = idx.codeByPath.get(norm) || {};
    const out = [];
    const seen = new Set();
    for (const c of Array.isArray(code.calls) ? code.calls : []) {
      const name = String(Array.isArray(c) ? c[0] : (c?.name || c?.target || '')).trim().toUpperCase();
      if (!name) continue;
      const lines = Array.isArray(c) && Array.isArray(c[1])
        ? c[1].map(Number).filter((n) => Number.isFinite(n) && n > 0)
        : (Array.isArray(c?.lines) ? c.lines.map(Number).filter((n) => Number.isFinite(n) && n > 0) : []);
      let targetPath = normalizePath(Array.isArray(c) ? (c[2] || '') : (c?.path || c?.target_path || ''));
      if (!targetPath) {
        const found = resolveFileByName(idx, name, 'program') || resolveFileByName(idx, name);
        if (found) targetPath = normalizePath(found.p);
      }
      const via = String(Array.isArray(c) ? (c[3] || '') : (c?.via || '')).trim().toUpperCase();
      const firstLine = lines.length ? Math.min(...lines) : 0;
      const key = `${targetPath || name}|${via}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({ name, path: targetPath, via, firstLine });
    }

    // Supplement from G.links if not in G.code
    const fid = 'f:' + norm;
    for (const l of idx.links) {
      if (!l || l.a !== fid || (l.k !== 'call' && l.k !== 'exec')) continue;
      if (typeof l.b !== 'string' || !l.b.startsWith('f:')) continue;
      const tp = normalizePath(l.b.slice(2));
      if (!tp || tp === norm) continue;
      const tf = idx.filesByPath.get(tp);
      const tName = String(tf?.name || stemOf(tp)).toUpperCase();
      if (out.some((x) => x.path === tp || x.name === tName)) continue;
      out.push({ name: tName, path: tp, via: l.k === 'exec' ? 'EXEC' : 'CALL', firstLine: 0 });
    }

    out.sort((a, b) => (a.firstLine || 999999) - (b.firstLine || 999999) || a.name.localeCompare(b.name));
    return out;
  }

  function getProgramDataDynamics(idx, progPath) {
    const norm = normalizePath(progPath);
    if (!norm) return [];
    const code = idx.codeByPath.get(norm) || {};
    const out = [];
    for (const d of Array.isArray(code.data) ? code.data : []) {
      const name = String(Array.isArray(d) ? d[0] : (d?.name || '')).trim().toUpperCase();
      if (!name) continue;
      const kind = String(Array.isArray(d) ? (d[1] || '') : (d?.kind || ''));
      const access = String(Array.isArray(d) ? (d[2] || '') : (d?.access || ''));
      const lines = Array.isArray(d) && Array.isArray(d[3])
        ? d[3].map(Number).filter((n) => Number.isFinite(n) && n > 0)
        : (Array.isArray(d?.lines) ? d.lines.map(Number).filter((n) => Number.isFinite(n) && n > 0) : []);
      const firstLine = lines.length ? Math.min(...lines) : 0;
      const dyn = classifyStaticDataDynamic(name, kind, access, firstLine);
      if (dyn) out.push(dyn);
    }
    return out;
  }

  function getProgramDataAccesses(idx, progPath) {
    const norm = normalizePath(progPath);
    if (!norm) return [];
    const code = idx.codeByPath.get(norm) || {};
    const out = [];
    const seen = new Set();

    for (const d of Array.isArray(code.data) ? code.data : []) {
      const name = String(Array.isArray(d) ? d[0] : (d?.name || '')).trim().toUpperCase();
      if (!name) continue;
      const kind = String(Array.isArray(d) ? (d[1] || '') : (d?.kind || ''));
      const access = String(Array.isArray(d) ? (d[2] || '') : (d?.access || ''));
      const lines = Array.isArray(d) && Array.isArray(d[3])
        ? d[3].map(Number).filter((n) => Number.isFinite(n) && n > 0)
        : (Array.isArray(d?.lines) ? d.lines.map(Number).filter((n) => Number.isFinite(n) && n > 0) : []);
      const firstLine = lines.length ? Math.min(...lines) : 0;
      if (classifyStaticDataDynamic(name, kind, access, firstLine)) continue;
      const rawKind = kind.trim().toLowerCase();
      const cls = classifyAccess(access, kind);
      const key = `${name}|${cls.verb}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({
        name,
        rawKind,
        storeKind: cls.isTable ? 'table' : (idx.storeKindByName.get(name) || 'dataset'),
        stepKind: cls.stepKind,
        verb: cls.verb,
        isWrite: cls.isWrite,
        isRead: cls.isRead,
        firstLine,
        layoutPath: idx.storeLayoutByName.get(name) || '',
      });
    }

    // Deduplicate logical COBOL `file` aliases when a resolved physical `dataset`/`vsam`
    // entry is emitted on the exact same source line.
    const physicalLines = new Set(
      out
        .filter((e) => (e.rawKind === 'dataset' || e.rawKind === 'vsam') && e.firstLine > 0)
        .map((e) => e.firstLine),
    );
    const deduped = physicalLines.size
      ? out.filter((e) => !(e.rawKind === 'file' && e.firstLine > 0 && physicalLines.has(e.firstLine)))
      : out;

    // Fallback to G.crud.cells when G.code[path].data is empty
    if (!deduped.length && idx.crudCells.length) {
      const fid = 'f:' + norm;
      const memIdx = idx.crudMembers.findIndex((m) => m && m.ref === fid);
      if (memIdx >= 0) {
        for (const cell of idx.crudCells) {
          if (!Array.isArray(cell) || cell[0] !== memIdx) continue;
          const st = idx.crudStores[cell[1]];
          if (!st || !st.name) continue;
          const letters = String(cell[2] || '');
          const lines = Array.isArray(cell[3]) ? cell[3].map(Number).filter((n) => n > 0) : [];
          const cls = classifyAccess(letters, st.kind || '');
          const name = String(st.name).toUpperCase();
          const key = `${name}|${cls.verb}`;
          if (seen.has(key)) continue;
          seen.add(key);
          deduped.push({
            name,
            rawKind: String(st.kind || '').trim().toLowerCase(),
            storeKind: cls.isTable ? 'table' : (idx.storeKindByName.get(name) || 'dataset'),
            stepKind: cls.stepKind,
            verb: cls.verb,
            isWrite: cls.isWrite,
            isRead: cls.isRead,
            firstLine: lines.length ? Math.min(...lines) : 0,
            layoutPath: idx.storeLayoutByName.get(name) || '',
          });
        }
      }
    }

    deduped.sort((a, b) => (a.firstLine || 999999) - (b.firstLine || 999999) || a.name.localeCompare(b.name));
    return deduped;
  }

  function getProgramScreens(idx, progPath, progName) {
    const norm = normalizePath(progPath);
    const nameUp = String(progName || stemOf(norm)).toUpperCase();
    const out = [];
    const seen = new Set();

    for (const sc of idx.screens) {
      if (!sc) continue;
      const sp = normalizePath(sc.file || '');
      const matches = (norm && sp === norm)
        || (sc.program && String(sc.program).toUpperCase() === nameUp)
        || (Array.isArray(sc.programs) && sc.programs.some((p) => String(p).toUpperCase() === nameUp));
      if (!matches) continue;
      const mapName = String(sc.map || sc.name || '').trim().toUpperCase();
      if (!mapName || seen.has(mapName)) continue;
      seen.add(mapName);
      let bmsPath = '';
      for (const b of sc.behind || []) {
        if (b?.id?.startsWith('f:')) {
          const bp = normalizePath(b.id.slice(2));
          if (isScreenFile(idx.filesByPath.get(bp), bp)) {
            bmsPath = bp;
            break;
          }
        }
      }
      if (!bmsPath) {
        const bmsFile = resolveFileByName(idx, mapName, 'bms') || resolveFileByName(idx, mapName, 'mfs');
        if (bmsFile) bmsPath = normalizePath(bmsFile.p);
      }
      out.push({ name: mapName, path: bmsPath, firstLine: 0 });
    }

    if (norm) {
      const fid = 'f:' + norm;
      for (const l of idx.links) {
        if (!l || l.a !== fid || typeof l.b !== 'string' || !l.b.startsWith('f:')) continue;
        const bp = normalizePath(l.b.slice(2));
        const bf = idx.filesByPath.get(bp);
        if (!isScreenFile(bf, bp)) continue;
        const mapName = String(bf?.name || stemOf(bp)).toUpperCase();
        if (seen.has(mapName)) continue;
        seen.add(mapName);
        out.push({ name: mapName, path: bp, firstLine: 0 });
      }
    }

    return out;
  }

  // ---------- JCL Batch Sequence Builder ----------
  function collectJclSteps(idx, item, liveAnalysis) {
    const jclPath = item.jclPath || '';
    const jobName = item.jobName || stemOf(jclPath) || 'JOB';
    const jobFid = jclPath ? 'f:' + jclPath : '';

    // Find member index in G.crud.members
    const crudMemIdx = idx.crudMembers.findIndex((m) => {
      if (!m) return false;
      if (jobFid && m.ref === jobFid) return true;
      return String(m.name || '').toUpperCase() === jobName.toUpperCase();
    });

    const stepList = [];
    const stepByKey = new Map();

    const getOrCreateStep = (stepNameRaw, pgmNameRaw, pgmPathRaw, lineRaw) => {
      const sName = String(stepNameRaw || '').trim().toUpperCase();
      let pName = String(pgmNameRaw || '').trim().toUpperCase();
      let pPath = normalizePath(pgmPathRaw || '');
      if (!pName && pPath) pName = String(idx.filesByPath.get(pPath)?.name || stemOf(pPath)).toUpperCase();
      if (!pPath && pName) {
        const f = resolveFileByName(idx, pName, 'program');
        if (f) pPath = normalizePath(f.p);
      }
      const key = sName || (pName ? `PGM:${pName}:${stepList.length}` : `STEP_${stepList.length + 1}`);
      if (sName && stepByKey.has(sName)) {
        const ex = stepByKey.get(sName);
        if (!ex.pgmName && pName) ex.pgmName = pName;
        if (!ex.pgmPath && pPath) ex.pgmPath = pPath;
        if (!ex.line && lineRaw) ex.line = Number(lineRaw) || 0;
        return ex;
      }
      const rec = {
        stepName: sName || `STEP${String(stepList.length + 1).padStart(2, '0')}0`,
        pgmName: pName || 'UTILITY',
        pgmPath: pPath,
        line: Number(lineRaw) || 0,
        reads: [],
        writes: [],
        extraCalls: [],
        readSet: new Set(),
        writeSet: new Set(),
      };
      stepList.push(rec);
      if (sName) stepByKey.set(sName, rec);
      return rec;
    };

    const addStoreIO = (stepRec, dir, storeNameRaw, storeKindRaw, ddLine, ddName, dispStr, verbOverride) => {
      const sName = String(storeNameRaw || '').trim().toUpperCase();
      if (!sName) return;
      const isTable = isTableKind(storeKindRaw) || idx.storeKindByName.get(sName) === 'table';
      const layoutPath = idx.storeLayoutByName.get(sName) || '';
      const entry = {
        name: sName,
        storeKind: isTable ? 'table' : 'dataset',
        ddLine: Number(ddLine) || 0,
        ddName: String(ddName || '').toUpperCase(),
        disp: String(dispStr || ''),
        verb: verbOverride || (isTable ? (dir === 'write' ? 'INSERT' : 'SELECT') : (dir === 'write' ? 'WRITE' : 'READ')),
        layoutPath,
      };
      if (dir === 'read') {
        if (!stepRec.readSet.has(sName)) {
          stepRec.readSet.add(sName);
          stepRec.reads.push(entry);
        } else if (entry.ddLine) {
          const prev = stepRec.reads.find((x) => x.name === sName);
          if (prev && !prev.ddLine) prev.ddLine = entry.ddLine;
        }
      } else if (!stepRec.writeSet.has(sName)) {
        stepRec.writeSet.add(sName);
        stepRec.writes.push(entry);
      } else if (entry.ddLine) {
        const prev = stepRec.writes.find((x) => x.name === sName);
        if (prev && !prev.ddLine) prev.ddLine = entry.ddLine;
      }
    };

    // 1. Live /api/source analysis.steps (when present)
    if (liveAnalysis && Array.isArray(liveAnalysis.steps) && liveAnalysis.steps.length) {
      for (const ls of liveAnalysis.steps) {
        if (!ls) continue;
        const rec = getOrCreateStep(ls.step || ls.name, ls.pgm || ls.program, ls.program_ref || ls.path, ls.line);
        for (const dd of Array.isArray(ls.dds) ? ls.dds : []) {
          if (!dd || !dd.dsn) continue;
          const dir = dispDirection(dd.disp || dd.coded, dd.effective, dd.letters);
          if (dir.read) addStoreIO(rec, 'read', dd.dsn, 'dataset', dd.line, dd.dd, dd.disp);
          if (dir.write) addStoreIO(rec, 'write', dd.dsn, 'dataset', dd.line, dd.dd, dd.disp);
        }
      }
    }

    // 2. G.crud.steps (authoritative step order + DISP + CRUD letters)
    for (const cs of idx.crudSteps) {
      if (!cs) continue;
      const match = (crudMemIdx >= 0 && cs.member === crudMemIdx)
        || (String(cs.job || '').toUpperCase() === jobName.toUpperCase());
      if (!match) continue;
      const firstDdLine = (cs.cells || []).flatMap((c) => (c.dds || []).map((d) => Number(d.line) || 0)).find((n) => n > 0) || 0;
      const rec = getOrCreateStep(cs.step, cs.program, cs.program_ref, firstDdLine);
      for (const cell of Array.isArray(cs.cells) ? cs.cells : []) {
        const st = idx.crudStores[cell.store];
        if (!st || !st.name) continue;
        const ddList = Array.isArray(cell.dds) ? cell.dds : [];
        const ddLine = ddList.length ? (Number(ddList[0].line) || 0) : 0;
        const ddName = ddList.length ? (ddList[0].dd || '') : '';
        const dir = dispDirection(cell.disp, ddList[0]?.effective, cell.letters);
        if (dir.read) addStoreIO(rec, 'read', st.name, st.kind, ddLine, ddName, cell.disp);
        if (dir.write) addStoreIO(rec, 'write', st.name, st.kind, ddLine, ddName, cell.disp);
      }
    }

    // 3. G.flows / G.more_flows steps (captures pure-compute steps & flow-ordered steps)
    let lastStepRec = null;
    for (const fs of Array.isArray(item.flowObj?.steps) ? item.flowObj.steps : []) {
      if (!fs) continue;
      const refPath = typeof fs.ref === 'string' && fs.ref.startsWith('f:') ? normalizePath(fs.ref.slice(2)) : '';
      if (refPath && refPath === jclPath && !fs.step && !parseFlowStepNote(fs.note).isStep) continue;
      const parsed = parseFlowStepNote(fs.note);
      if (parsed.isCallee) {
        if (lastStepRec && parsed.calleeName) {
          lastStepRec.extraCalls.push({ name: parsed.calleeName, path: refPath });
        }
        continue;
      }
      const sName = fs.step || parsed.stepName || '';
      const pName = fs.pgm || fs.program || parsed.pgmName || (refPath && refPath !== jclPath ? stemOf(refPath) : '');
      if (!sName && !pName) continue;
      const pPath = refPath && refPath !== jclPath ? refPath : '';
      lastStepRec = getOrCreateStep(sName, pName, pPath, fs.line);
      // Optional inline DD metadata on flow steps
      const inlineDds = Array.isArray(fs.dds) ? fs.dds : [];
      for (const dd of inlineDds) {
        if (!dd || !dd.dsn) continue;
        const dir = dispDirection(dd.disp, dd.effective, dd.letters);
        if (dir.read) addStoreIO(lastStepRec, 'read', dd.dsn, 'dataset', dd.line, dd.dd, dd.disp);
        if (dir.write) addStoreIO(lastStepRec, 'write', dd.dsn, 'dataset', dd.line, dd.dd, dd.disp);
      }
    }

    // 4. G.crud.disp (adds DD line numbers & datasets when crud.steps wasn't populated)
    for (const entry of idx.crudDisp) {
      if (!Array.isArray(entry) || entry.length < 3) continue;
      const mem = idx.crudMembers[entry[0]];
      const st = idx.crudStores[entry[1]];
      if (!mem || !st || !st.name) continue;
      const memPath = normalizePath(mem.ref || '');
      const match = (jclPath && memPath === jclPath)
        || String(mem.name || '').toUpperCase() === jobName.toUpperCase();
      if (!match) continue;
      for (const u of Array.isArray(entry[2]) ? entry[2] : []) {
        if (!Array.isArray(u)) continue;
        const [uStep, uDd, uCoded, uEff, uLine] = u;
        const rec = (uStep && stepByKey.get(String(uStep).toUpperCase()))
          || getOrCreateStep(uStep, '', '', uLine);
        const dir = dispDirection(uCoded, uEff, '');
        if (dir.read) addStoreIO(rec, 'read', st.name, st.kind, uLine, uDd, uCoded || uEff);
        if (dir.write) addStoreIO(rec, 'write', st.name, st.kind, uLine, uDd, uCoded || uEff);
      }
    }

    // 5. Live /api/source analysis.dds (enriches DD line numbers & any missing DDs)
    if (liveAnalysis && Array.isArray(liveAnalysis.dds)) {
      for (const dd of liveAnalysis.dds) {
        if (!dd || !dd.dsn) continue;
        const sName = String(dd.step || '').toUpperCase();
        const dsnUp = String(dd.dsn).trim().toUpperCase();
        const rec = (sName && stepByKey.get(sName)) || getOrCreateStep(sName, dd.pgm, '', dd.line);
        const hasMeta = Boolean(dd.disp || dd.effective || dd.letters);
        if (!hasMeta && (rec.readSet.has(dsnUp) || rec.writeSet.has(dsnUp))) {
          for (const list of [rec.reads, rec.writes]) {
            const existing = list.find((x) => x.name === dsnUp);
            if (existing) {
              if (!existing.ddLine && dd.line) existing.ddLine = Number(dd.line) || 0;
              if (!existing.ddName && dd.dd) existing.ddName = String(dd.dd).toUpperCase();
            }
          }
          continue;
        }
        const dir = dispDirection(dd.disp, dd.effective, dd.letters);
        if (dir.read) addStoreIO(rec, 'read', dd.dsn, 'dataset', dd.line, dd.dd, dd.disp);
        if (dir.write) addStoreIO(rec, 'write', dd.dsn, 'dataset', dd.line, dd.dd, dd.disp);
      }
    }

    // 6. G.lineage.edges (links input store -> step -> output store!)
    for (const e of idx.lineageEdges) {
      if (!e) continue;
      const ejf = normalizePath(e.jf || '');
      const match = (jclPath && ejf === jclPath)
        || (e.j && String(e.j).toUpperCase() === jobName.toUpperCase());
      if (!match) continue;
      const sStore = idx.lineageStores[e.s];
      const tStore = idx.lineageStores[e.t];
      const stKey = String(e.st || '').toUpperCase();
      const rec = (stKey && stepByKey.get(stKey))
        || stepList.find((x) => e.p && x.pgmName.toUpperCase() === String(e.p).toUpperCase())
        || getOrCreateStep(stKey, e.p, e.pf, 0);
      if (sStore?.name) addStoreIO(rec, 'read', sStore.name, sStore.kind, 0, '', '');
      if (tStore?.name) addStoreIO(rec, 'write', tStore.name, tStore.kind, 0, '', '');
    }

    return stepList;
  }

  function buildJclSequence(idx, item, opts) {
    const col = createSequenceCollector();
    const jclPath = item.jclPath || '';
    const jobName = item.jobName || stemOf(jclPath) || 'JOB';
    const jobLifeId = `job:${jclPath || jobName}`;
    col.ensureLifeline(jobLifeId, jobName, jclPath || 'JCL Job', 'job', jclPath);

    const liveMap = buildLiveAnalysisMap(opts || {}, jclPath);
    const jclLiveAnalysis = (jclPath && liveMap.get(jclPath)) || opts?.liveAnalysis || null;
    const orderedSteps = collectJclSteps(idx, item, jclLiveAnalysis);
    const dynTracker = createDynamicTracker(col, idx);

    const liveJclDynamics = getLiveDynamicsForPath(liveMap, jclPath, true)
      .map((d) => ({ ...d, consumed: false }));

    for (let stepIdx = 0; stepIdx < orderedSteps.length; stepIdx += 1) {
      const st = orderedSteps[stepIdx];
      const nextStepLine = orderedSteps[stepIdx + 1]?.line || 0;
      const pgmKey = st.pgmPath || st.pgmName;
      const pgmLifeId = `pgm:${pgmKey}`;
      const pgmLife = col.ensureLifeline(
        pgmLifeId,
        st.pgmName,
        st.pgmPath || 'Utility / System PGM',
        'program',
        st.pgmPath,
      );
      if (!pgmLife) continue;

      // 1. Job -> Step Program (EXEC)
      col.addStep({
        fromId: jobLifeId,
        toId: pgmLifeId,
        label: `${st.stepName} · EXEC ${st.pgmName}`,
        detail: `${st.stepName} · EXEC PGM=${st.pgmName}${st.line ? ` (line ${st.line})` : ''}`,
        kind: 'exec',
        leftPath: jclPath,
        rightPath: st.pgmPath,
        target: st.pgmName,
        leftLine: st.line || 0,
        rightLine: 0,
      });

      // 1b. JCL step-level dynamic/runtime boundaries (control-card utilities, COND=/IF, symbolics)
      const pgmUp = String(st.pgmName || '').toUpperCase();
      const stepUp = String(st.stepName || '').toUpperCase();
      let matchedLiveUtil = false;
      for (const ld of liveJclDynamics) {
        if (ld.consumed) continue;
        if (ld.kind === 'utility_control_card' && ld.target.toUpperCase() === pgmUp) {
          const lineFits = !st.line || !ld.line || ld.line === st.line
            || (ld.line >= st.line && (!nextStepLine || ld.line < nextStepLine));
          if (lineFits) {
            ld.consumed = true;
            matchedLiveUtil = true;
            dynTracker.record({
              fromId: pgmLifeId,
              kind: 'utility_control_card',
              target: ld.target || pgmUp,
              sourcePath: ld.sourcePath || jclPath,
              sourceLabel: jobName,
              line: ld.line || st.line || 0,
              detail: ld.detail,
              preferDetail: true,
            });
            break;
          }
        }
      }
      if (!matchedLiveUtil && CONTROL_CARD_UTILITIES.has(pgmUp)) {
        dynTracker.record({
          fromId: pgmLifeId,
          kind: 'utility_control_card',
          target: pgmUp,
          sourcePath: jclPath,
          sourceLabel: jobName,
          line: st.line || 0,
          detail: `${st.stepName} · ${pgmUp} driven by SYSIN/SYSTSIN control cards`,
        });
      }
      for (const ld of liveJclDynamics) {
        if (ld.consumed) continue;
        if (ld.kind !== 'jcl_cond' && ld.kind !== 'jcl_symbolic') continue;
        const targetUp = ld.target.toUpperCase();
        const matchesStep = (stepUp && targetUp === stepUp)
          || (st.line > 0 && ld.line >= st.line && (!nextStepLine || ld.line < nextStepLine));
        if (!matchesStep) continue;
        ld.consumed = true;
        dynTracker.record({
          fromId: jobLifeId,
          kind: ld.kind,
          target: ld.target || st.stepName,
          sourcePath: ld.sourcePath || jclPath,
          sourceLabel: jobName,
          line: ld.line || st.line || 0,
          detail: ld.detail,
          preferDetail: true,
        });
      }

      // Merge program-level G.code[pgmPath].data into reads & writes (especially DB2 SQL tables!)
      const codeData = st.pgmPath ? getProgramDataAccesses(idx, st.pgmPath) : [];
      const hasStepDatasetDds = st.reads.some((r) => r.storeKind === 'dataset')
        || st.writes.some((w) => w.storeKind === 'dataset');
      const dataLineByName = new Map();
      const extraReads = [];
      const extraWrites = [];
      for (const da of codeData) {
        if (!dataLineByName.has(da.name) && da.firstLine) {
          dataLineByName.set(da.name, da.firstLine);
        }
        // When a JCL step already declares physical dataset DDs, suppress redundant
        // logical COBOL FD/SELECT `file` aliases so only physical datasets & DB2 tables appear.
        if (da.rawKind === 'file' && hasStepDatasetDds) continue;
        if (da.isRead && !st.readSet.has(da.name)) {
          st.readSet.add(da.name);
          extraReads.push({
            name: da.name,
            storeKind: da.storeKind,
            ddLine: 0,
            progLine: da.firstLine,
            ddName: '',
            disp: '',
            verb: da.verb,
            layoutPath: da.layoutPath,
          });
        }
        if (da.isWrite && !st.writeSet.has(da.name)) {
          st.writeSet.add(da.name);
          extraWrites.push({
            name: da.name,
            storeKind: da.storeKind,
            ddLine: 0,
            progLine: da.firstLine,
            ddName: '',
            disp: '',
            verb: da.verb,
            layoutPath: da.layoutPath,
          });
        }
      }

      // 2. Step Input Reads (datasets & DB2 tables)
      for (const rd of [...st.reads, ...extraReads]) {
        const storeId = `store:${rd.name}`;
        const storeLife = col.ensureLifeline(
          storeId,
          rd.name,
          rd.storeKind === 'table' ? 'DB2 Table' : 'Dataset',
          rd.storeKind,
          rd.layoutPath,
        );
        if (!storeLife) continue;
        const isTable = rd.storeKind === 'table';
        const progLine = rd.progLine || dataLineByName.get(rd.name) || 0;
        const leftPath = st.pgmPath || jclPath;
        const rightPath = rd.layoutPath || (st.pgmPath && jclPath && !isTable ? jclPath : '');
        const leftLine = st.pgmPath ? (progLine || 0) : (rd.ddLine || 0);
        const rightLine = rightPath === jclPath ? (rd.ddLine || 0) : 0;
        const verb = rd.verb || (isTable ? 'SELECT' : 'READ');
        col.addStep({
          fromId: pgmLifeId,
          toId: storeId,
          label: `${verb} ${rd.name}`,
          detail: `${st.stepName} · ${st.pgmName} ${verb} ${rd.name}${rd.ddName ? ` (DD ${rd.ddName})` : ''}${rd.disp ? ` DISP=${rd.disp}` : ''}`,
          kind: isTable ? 'sql' : 'read',
          leftPath,
          rightPath,
          target: rd.name,
          leftLine,
          rightLine,
        });
      }

      // 3. Subprogram CALLs in source line order
      const calls = st.pgmPath ? getProgramCalls(idx, st.pgmPath) : [];
      for (const ec of st.extraCalls) {
        if (!calls.some((c) => c.name === ec.name || (ec.path && c.path === ec.path))) {
          const f = ec.path ? idx.filesByPath.get(ec.path) : resolveFileByName(idx, ec.name, 'program');
          calls.push({ name: ec.name, path: ec.path || normalizePath(f?.p || ''), via: 'CALL', firstLine: 0 });
        }
      }
      for (const c of calls) {
        const dynCall = classifyStaticCallDynamic(c);
        if (dynCall) {
          dynTracker.record({
            fromId: pgmLifeId,
            kind: dynCall.kind,
            target: dynCall.target,
            sourcePath: st.pgmPath,
            sourceLabel: st.pgmName,
            line: dynCall.line,
            detail: dynCall.detail,
          });
          continue;
        }
        const calleeId = `pgm:${c.path || c.name}`;
        const calleeLife = col.ensureLifeline(
          calleeId,
          c.name,
          c.path || 'External Program',
          'program',
          c.path,
        );
        if (!calleeLife) continue;
        const verb = c.via && c.via !== 'CALL' ? c.via : 'CALL';
        col.addStep({
          fromId: pgmLifeId,
          toId: calleeId,
          label: `${verb} ${c.name}`,
          detail: `${st.pgmName} → ${verb} ${c.name}${c.firstLine ? ` (line ${c.firstLine})` : ''}`,
          kind: 'call',
          leftPath: st.pgmPath,
          rightPath: c.path,
          target: c.name,
          leftLine: c.firstLine || 0,
          rightLine: 0,
        });

        // Include direct data accesses & dynamic boundaries of called subprogram (1 hop)
        if (c.path) {
          for (const da of getProgramDataAccesses(idx, c.path).slice(0, 4)) {
            const storeId = `store:${da.name}`;
            const storeLife = col.ensureLifeline(
              storeId,
              da.name,
              da.storeKind === 'table' ? 'DB2 Table' : 'Dataset',
              da.storeKind,
              da.layoutPath,
            );
            if (!storeLife) continue;
            col.addStep({
              fromId: calleeId,
              toId: storeId,
              label: `${da.verb} ${da.name}`,
              detail: `${c.name} ${da.verb} ${da.name}${da.firstLine ? ` (line ${da.firstLine})` : ''}`,
              kind: da.stepKind,
              leftPath: c.path,
              rightPath: da.layoutPath,
              target: da.name,
              leftLine: da.firstLine || 0,
              rightLine: 0,
            });
          }
          const subDyns = [
            ...getLiveDynamicsForPath(liveMap, c.path, false).map((d) => ({ ...d, preferDetail: true })),
            ...getProgramDataDynamics(idx, c.path).map((d) => ({ ...d, preferDetail: false })),
            ...getHealthDynamicsForPath(idx, c.path).map((d) => ({ ...d, preferDetail: false })),
          ];
          subDyns.sort((a, b) => (a.line || 999999) - (b.line || 999999));
          for (const sd of subDyns) {
            dynTracker.record({
              fromId: calleeId,
              kind: sd.kind,
              target: sd.target,
              sourcePath: sd.sourcePath || c.path,
              sourceLabel: c.name,
              line: sd.line,
              detail: sd.detail,
              preferDetail: sd.preferDetail,
            });
          }
        }
      }

      // 3b. Step program-level dynamic/runtime boundaries (live analysis, CICS/MQ data, health issues)
      if (st.pgmPath) {
        const pgmDyns = [
          ...getLiveDynamicsForPath(liveMap, st.pgmPath, false).map((d) => ({ ...d, preferDetail: true })),
          ...getProgramDataDynamics(idx, st.pgmPath).map((d) => ({ ...d, preferDetail: false })),
          ...getHealthDynamicsForPath(idx, st.pgmPath).map((d) => ({ ...d, preferDetail: false })),
        ];
        for (const ld of liveJclDynamics) {
          if (!ld.consumed && ld.sourcePath === st.pgmPath) {
            ld.consumed = true;
            pgmDyns.push({ ...ld, preferDetail: true });
          }
        }
        pgmDyns.sort((a, b) => (a.line || 999999) - (b.line || 999999));
        for (const pd of pgmDyns) {
          dynTracker.record({
            fromId: pgmLifeId,
            kind: pd.kind,
            target: pd.target,
            sourcePath: pd.sourcePath || st.pgmPath,
            sourceLabel: st.pgmName,
            line: pd.line,
            detail: pd.detail,
            preferDetail: pd.preferDetail,
          });
        }
      }

      // 4. Step Output Writes (datasets & DB2 INSERT/UPDATE/DELETE)
      for (const wr of [...st.writes, ...extraWrites]) {
        const storeId = `store:${wr.name}`;
        const storeLife = col.ensureLifeline(
          storeId,
          wr.name,
          wr.storeKind === 'table' ? 'DB2 Table' : 'Dataset',
          wr.storeKind,
          wr.layoutPath,
        );
        if (!storeLife) continue;
        const isTable = wr.storeKind === 'table';
        const progLine = wr.progLine || dataLineByName.get(wr.name) || 0;
        const leftPath = st.pgmPath || jclPath;
        const rightPath = wr.layoutPath || (st.pgmPath && jclPath && !isTable ? jclPath : '');
        const leftLine = st.pgmPath ? (progLine || 0) : (wr.ddLine || 0);
        const rightLine = rightPath === jclPath ? (wr.ddLine || 0) : 0;
        const verb = wr.verb || (isTable ? 'INSERT' : 'WRITE');
        col.addStep({
          fromId: pgmLifeId,
          toId: storeId,
          label: `${verb} ${wr.name}`,
          detail: `${st.stepName} · ${st.pgmName} ${verb} ${wr.name}${wr.ddName ? ` (DD ${wr.ddName})` : ''}${wr.disp ? ` DISP=${wr.disp}` : ''}`,
          kind: isTable ? 'sql' : 'write',
          leftPath,
          rightPath,
          target: wr.name,
          leftLine,
          rightLine,
        });
      }
    }

    // 5. Remaining job-level JCL dynamics (JOB-level COND=, unmatched symbolics, JCL health issues)
    for (const ld of liveJclDynamics) {
      if (ld.consumed) continue;
      dynTracker.record({
        fromId: jobLifeId,
        kind: ld.kind,
        target: ld.target,
        sourcePath: ld.sourcePath || jclPath,
        sourceLabel: jobName,
        line: ld.line,
        detail: ld.detail,
        preferDetail: true,
      });
    }
    for (const hd of getHealthDynamicsForPath(idx, jclPath)) {
      dynTracker.record({
        fromId: jobLifeId,
        kind: hd.kind,
        target: hd.target,
        sourcePath: jclPath,
        sourceLabel: jobName,
        line: hd.line,
        detail: hd.detail,
      });
    }

    col.finalizeDynamicLifeline();

    const baseSub = `${jclPath || jobName} · ${orderedSteps.length} ${orderedSteps.length === 1 ? 'JCL step' : 'JCL steps'}`;
    return {
      title: `Job ${jobName}`,
      subtitle: col.isTruncated() ? `${baseSub} (trimmed to fit)` : baseSub,
      mode: 'jcl',
      lifelines: col.lifelines,
      steps: col.steps,
      dynamics: dynTracker.dynamics,
      jclPath,
      rootPath: jclPath,
    };
  }

  // ---------- CICS / Online & Program Call Chain Builder (BFS <= 4, cycle-safe) ----------
  function buildCallChainSequence(idx, item, opts) {
    const col = createSequenceCollector();
    const isCics = item.mode === 'cics';
    const rootPath = normalizePath(isCics ? item.entryPath : item.progPath);
    const rootName = String(isCics ? item.entryName : item.progName || stemOf(rootPath) || 'PROGRAM').toUpperCase();
    const rootLifeId = `pgm:${rootPath || rootName}`;
    const liveMap = buildLiveAnalysisMap(opts || {}, rootPath);
    const dynTracker = createDynamicTracker(col, idx);

    if (isCics) {
      const tranId = `tran:${item.tranCode}`;
      col.ensureLifeline(
        tranId,
        item.tranCode,
        `${item.tranKind || 'CICS'} Transaction`,
        'tran',
        item.csdPath || '',
      );
      col.ensureLifeline(rootLifeId, rootName, rootPath || 'Entry Program', 'program', rootPath);
      col.addStep({
        fromId: tranId,
        toId: rootLifeId,
        label: `INVOKE ${rootName}`,
        detail: `${item.tranKind || 'CICS'} Transaction ${item.tranCode} → ${rootName}`,
        kind: 'exec',
        leftPath: item.csdPath || '',
        rightPath: rootPath,
        target: rootName,
        leftLine: item.routeLine || 0,
        rightLine: 0,
      });
    } else {
      col.ensureLifeline(rootLifeId, rootName, rootPath || 'Program', 'program', rootPath);
    }

    const visited = new Set([rootPath || rootName]);
    const queue = [{ path: rootPath, name: rootName, lifeId: rootLifeId, depth: 0 }];

    while (queue.length > 0) {
      const cur = queue.shift();
      const events = [];

      // Collect screens, calls, data accesses, and dynamic/runtime boundaries for this program
      for (const sc of getProgramScreens(idx, cur.path, cur.name)) {
        events.push({ type: 'screen', line: sc.firstLine || 0, order: 0, data: sc });
      }
      for (const da of getProgramDataAccesses(idx, cur.path)) {
        events.push({ type: 'data', line: da.firstLine || 0, order: da.isWrite ? 2 : 1, data: da });
      }
      for (const cl of getProgramCalls(idx, cur.path)) {
        const dynCall = classifyStaticCallDynamic(cl);
        if (dynCall) {
          events.push({
            type: 'dynamic',
            line: dynCall.line || 0,
            order: 1,
            data: { ...dynCall, sourcePath: cur.path, sourceLabel: cur.name, preferDetail: false },
          });
        } else {
          events.push({ type: 'call', line: cl.firstLine || 0, order: 1, data: cl });
        }
      }
      for (const dd of getProgramDataDynamics(idx, cur.path)) {
        events.push({
          type: 'dynamic',
          line: dd.line || 0,
          order: 1,
          data: { ...dd, sourcePath: cur.path, sourceLabel: cur.name, preferDetail: false },
        });
      }
      for (const ld of getLiveDynamicsForPath(liveMap, cur.path, cur.depth === 0)) {
        events.push({
          type: 'dynamic',
          line: ld.line || 0,
          order: 1,
          data: { ...ld, sourcePath: ld.sourcePath || cur.path, sourceLabel: cur.name, preferDetail: true },
        });
      }
      for (const hd of getHealthDynamicsForPath(idx, cur.path)) {
        events.push({
          type: 'dynamic',
          line: hd.line || 0,
          order: 2,
          data: { ...hd, sourcePath: cur.path, sourceLabel: cur.name, preferDetail: false },
        });
      }

      // Source line order ascending (line-numbered events first, then unnumbered by order)
      events.sort((a, b) => (a.line || 999999) - (b.line || 999999) || a.order - b.order);

      for (const ev of events) {
        if (ev.type === 'screen') {
          const sc = ev.data;
          const scId = `screen:${sc.path || sc.name}`;
          const scLife = col.ensureLifeline(scId, sc.name, sc.path || 'BMS/MFS Screen', 'screen', sc.path);
          if (!scLife) continue;
          col.addStep({
            fromId: cur.lifeId,
            toId: scId,
            label: `MAP ${sc.name}`,
            detail: `${cur.name} ↔ Screen Map ${sc.name}`,
            kind: 'screen',
            leftPath: cur.path,
            rightPath: sc.path,
            target: sc.name,
            leftLine: ev.line || 0,
            rightLine: 0,
          });
        } else if (ev.type === 'data') {
          const da = ev.data;
          const storeId = `store:${da.name}`;
          const storeLife = col.ensureLifeline(
            storeId,
            da.name,
            da.storeKind === 'table' ? 'DB2 Table' : 'Dataset',
            da.storeKind,
            da.layoutPath,
          );
          if (!storeLife) continue;
          col.addStep({
            fromId: cur.lifeId,
            toId: storeId,
            label: `${da.verb} ${da.name}`,
            detail: `${cur.name} ${da.verb} ${da.name}${da.firstLine ? ` (line ${da.firstLine})` : ''}`,
            kind: da.stepKind,
            leftPath: cur.path,
            rightPath: da.layoutPath,
            target: da.name,
            leftLine: da.firstLine || 0,
            rightLine: 0,
          });
        } else if (ev.type === 'dynamic') {
          const dd = ev.data;
          dynTracker.record({
            fromId: cur.lifeId,
            kind: dd.kind,
            target: dd.target,
            sourcePath: dd.sourcePath || cur.path,
            sourceLabel: dd.sourceLabel || cur.name,
            line: dd.line,
            detail: dd.detail,
            preferDetail: dd.preferDetail,
          });
        } else if (ev.type === 'call') {
          const cl = ev.data;
          const calleeKey = cl.path || cl.name;
          const calleeId = `pgm:${calleeKey}`;
          const calleeLife = col.ensureLifeline(
            calleeId,
            cl.name,
            cl.path || 'External Program',
            'program',
            cl.path,
          );
          if (!calleeLife) continue;
          const verb = cl.via || 'CALL';
          const isCycle = visited.has(calleeKey);
          col.addStep({
            fromId: cur.lifeId,
            toId: calleeId,
            label: `${verb} ${cl.name}`,
            detail: `${cur.name} → ${verb} ${cl.name}${cl.firstLine ? ` (line ${cl.firstLine})` : ''}${isCycle ? ' (cycle)' : ''}`,
            kind: 'call',
            leftPath: cur.path,
            rightPath: cl.path,
            target: cl.name,
            leftLine: cl.firstLine || 0,
            rightLine: 0,
          });
          if (!isCycle && cur.depth < MAX_BFS_DEPTH && cl.path) {
            visited.add(calleeKey);
            queue.push({ path: cl.path, name: cl.name, lifeId: calleeId, depth: cur.depth + 1 });
          }
        }
      }
    }

    col.finalizeDynamicLifeline();

    const title = isCics ? `${item.tranKind || 'CICS'} Tran ${item.tranCode}` : `Program ${rootName}`;
    const baseSub = isCics
      ? `Entry ${rootName}${rootPath ? ` (${rootPath})` : ''} · BFS depth ≤ ${MAX_BFS_DEPTH}`
      : `${rootPath || rootName} · Call chain (depth ≤ ${MAX_BFS_DEPTH})`;
    return {
      title,
      subtitle: col.isTruncated() ? `${baseSub} (trimmed to fit)` : baseSub,
      mode: isCics ? 'cics' : 'program',
      lifelines: col.lifelines,
      steps: col.steps,
      dynamics: dynTracker.dynamics,
      jclPath: '',
      rootPath,
    };
  }

  // ---------- Pure Public Model Builder ----------
  function buildSequenceModel(graph, opts) {
    const idx = buildIndex(graph);
    const catalog = buildFlowCatalog(idx, opts || {});
    const selected = selectFlow(idx, catalog, opts || {});

    const flows = catalog.items.map((it) => ({
      id: it.id,
      label: it.label,
      mode: it.mode,
    }));

    if (!selected) {
      return {
        title: 'Execution Sequence',
        subtitle: 'No batch jobs, transactions, or programs found in this map.',
        mode: 'program',
        flows,
        activeFlowId: '',
        lifelines: [],
        steps: [],
        dynamics: [],
      };
    }

    const built = selected.mode === 'jcl'
      ? buildJclSequence(idx, selected, opts || {})
      : buildCallChainSequence(idx, selected, opts || {});

    return {
      title: built.title,
      subtitle: built.subtitle,
      mode: built.mode,
      flows,
      activeFlowId: selected.id,
      lifelines: built.lifelines,
      steps: built.steps,
      dynamics: built.dynamics || [],
      _jclPath: built.jclPath || '',
      _rootPath: built.rootPath || '',
    };
  }

  // ---------- View Filtering (Show Data I/O Toggle) ----------
  function filterModelForView(model, showDataIo) {
    if (!model) return { lifelines: [], steps: [] };
    if (showDataIo !== false) {
      return { lifelines: model.lifelines || [], steps: model.steps || [] };
    }
    const filteredSteps = (model.steps || []).filter((st) => !DATA_IO_KINDS.has(st.kind));
    const usedIds = new Set();
    if (model.lifelines && model.lifelines.length) usedIds.add(model.lifelines[0].id);
    for (const st of filteredSteps) {
      usedIds.add(st.fromId);
      usedIds.add(st.toId);
    }
    const filteredLifelines = (model.lifelines || []).filter((l) => usedIds.has(l.id));
    return { lifelines: filteredLifelines, steps: filteredSteps };
  }

  // ---------- SVG Rendering & Standalone Export ----------
  function activeTheme() {
    if (typeof document !== 'undefined' && document.documentElement?.getAttribute?.('data-theme') === 'light') {
      return 'light';
    }
    return 'dark';
  }

  function buildStandaloneStyle(theme) {
    const p = EXPORT_PALETTES[theme === 'light' ? 'light' : 'dark'];
    return [
      `.zl-seq-svg { background: ${p.bg}; font-family: Inter, system-ui, -apple-system, sans-serif; }`,
      `.zl-seq-life-card { fill: ${p.card}; stroke: ${p.cardStroke}; stroke-width: 1.25; }`,
      `.zl-seq-life-stem { stroke: ${p.stem}; stroke-width: 1.4; stroke-dasharray: 5 5; }`,
      `.zl-seq-stem-dynamic { stroke: ${p.dynamicStem}; stroke-width: 1.6; stroke-dasharray: 5 4; }`,
      `.zl-seq-life-tag { font-family: 'JetBrains Mono', ui-monospace, monospace; font-size: 9.5px; font-weight: 700; letter-spacing: .06em; }`,
      `.zl-seq-life-name { fill: ${p.text}; font-family: 'JetBrains Mono', ui-monospace, monospace; font-size: 11.5px; font-weight: 600; }`,
      `.zl-seq-life-sub { fill: ${p.sub}; font-size: 10px; }`,
      `.zl-seq-life-job .zl-seq-life-accent, .zl-seq-life-job .zl-seq-life-tag { fill: ${p.job}; }`,
      `.zl-seq-life-tran .zl-seq-life-accent, .zl-seq-life-tran .zl-seq-life-tag { fill: ${p.tran}; }`,
      `.zl-seq-life-program .zl-seq-life-accent, .zl-seq-life-program .zl-seq-life-tag { fill: ${p.program}; }`,
      `.zl-seq-life-dataset .zl-seq-life-accent, .zl-seq-life-dataset .zl-seq-life-tag { fill: ${p.dataset}; }`,
      `.zl-seq-life-table .zl-seq-life-accent, .zl-seq-life-table .zl-seq-life-tag { fill: ${p.table}; }`,
      `.zl-seq-life-screen .zl-seq-life-accent, .zl-seq-life-screen .zl-seq-life-tag { fill: ${p.screen}; }`,
      `.zl-seq-life-copybook .zl-seq-life-accent, .zl-seq-life-copybook .zl-seq-life-tag { fill: ${p.copybook}; }`,
      `.zl-seq-life-dynamic .zl-seq-life-card { fill: ${p.dynamicFill}; stroke: ${p.dynamic}; stroke-width: 1.5; stroke-dasharray: 5 3; }`,
      `.zl-seq-life-dynamic .zl-seq-life-accent, .zl-seq-life-dynamic .zl-seq-life-tag { fill: ${p.dynamic}; }`,
      `.zl-seq-hit { fill: none; stroke: transparent; stroke-width: 18; }`,
      `.zl-seq-arrow { fill: none; stroke-width: 2; }`,
      `.zl-seq-kind-exec .zl-seq-arrow { stroke: ${p.exec}; }`,
      `.zl-seq-kind-call .zl-seq-arrow { stroke: ${p.call}; }`,
      `.zl-seq-kind-read .zl-seq-arrow { stroke: ${p.read}; stroke-dasharray: 6 4; }`,
      `.zl-seq-kind-write .zl-seq-arrow { stroke: ${p.write}; }`,
      `.zl-seq-kind-sql .zl-seq-arrow { stroke: ${p.sql}; }`,
      `.zl-seq-kind-screen .zl-seq-arrow { stroke: ${p.tran}; }`,
      `.zl-seq-kind-copy .zl-seq-arrow { stroke: ${p.copy}; stroke-dasharray: 4 3; }`,
      `.zl-seq-kind-dynamic .zl-seq-arrow { stroke: ${p.dynamic}; stroke-dasharray: 6 4; stroke-width: 2.2; }`,
      `.zl-seq-pill { fill: ${p.card}; stroke: ${p.cardStroke}; stroke-width: 1; }`,
      `.zl-seq-pill-txt { fill: ${p.text}; font-family: 'JetBrains Mono', ui-monospace, monospace; font-size: 10.5px; font-weight: 500; }`,
      `.zl-seq-kind-dynamic .zl-seq-pill { fill: ${p.dynamicFill}; stroke: ${p.dynamic}; stroke-dasharray: 4 2; }`,
      `.zl-seq-kind-dynamic .zl-seq-pill-txt { fill: ${p.dynamicText}; font-weight: 600; }`,
      `.zl-seq-num-bg { fill: ${p.numBg}; stroke: ${p.cardStroke}; stroke-width: 1; }`,
      `.zl-seq-num-txt { fill: ${p.numText}; font-family: 'JetBrains Mono', ui-monospace, monospace; font-size: 9.5px; font-weight: 700; }`,
      `.zl-seq-kind-dynamic .zl-seq-num-bg { fill: ${p.dynamicFill}; stroke: ${p.dynamic}; }`,
      `.zl-seq-kind-dynamic .zl-seq-num-txt { fill: ${p.dynamicText}; }`,
      `.zl-seq-prod-hint-bg { fill: ${p.card}; stroke: ${p.read}; stroke-width: 1; }`,
      `.zl-seq-prod-hint-txt { fill: ${p.read}; font-family: 'JetBrains Mono', ui-monospace, monospace; font-size: 9.5px; font-weight: 600; }`,
    ].join('\n');
  }

  function renderSequenceSvg(model, opts = {}) {
    const showDataIo = opts.showDataIo !== false;
    const standalone = Boolean(opts.standalone);
    const theme = opts.theme || activeTheme();
    const pal = EXPORT_PALETTES[theme === 'light' ? 'light' : 'dark'];

    const { lifelines, steps } = filterModelForView(model, showDataIo);
    if (!lifelines.length) {
      return { svg: '', width: 0, height: 0, lifelineCount: 0, stepCount: 0 };
    }

    const HEADER_W = 162;
    const HEADER_H = 54;
    const COL_W = 190;
    const PAD_X = 28;
    const HEADER_Y = 16;
    const STEP_START_Y = HEADER_Y + HEADER_H + 34;
    const ROW_H = 52;
    const PROD_HINT_EXTRA_H = 24;
    const SHOW_FOOTER_CAPS = steps.length >= 6;
    const PAD_BOTTOM = SHOW_FOOTER_CAPS ? 74 : 28;

    const getObservedTargets = (st) => (
      st.kind === 'dynamic' && Array.isArray(st.observedTargets) && st.observedTargets.length
        ? st.observedTargets
        : null
    );
    const stepYs = [];
    let cursorY = STEP_START_Y;
    for (let i = 0; i < steps.length; i += 1) {
      stepYs.push(cursorY);
      cursorY += ROW_H + (getObservedTargets(steps[i]) ? PROD_HINT_EXTRA_H : 0);
    }

    const width = Math.max(540, PAD_X * 2 + lifelines.length * COL_W);
    const stemEndY = (steps.length ? cursorY : STEP_START_Y + ROW_H) + 6;
    const height = stemEndY + PAD_BOTTOM;

    const xOf = new Map();
    lifelines.forEach((l, i) => {
      xOf.set(l.id, PAD_X + i * COL_W + Math.floor(COL_W / 2));
    });

    const markerDefs = [
      ['exec', pal.exec],
      ['call', pal.call],
      ['read', pal.read],
      ['write', pal.write],
      ['sql', pal.sql],
      ['screen', pal.tran],
      ['copy', pal.copy],
      ['dynamic', pal.dynamic],
      ['hi', pal.hi],
    ].map(([k, color]) => (
      `<marker id="zl-seq-arr-${k}" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">`
      + `<path d="M 1 1.5 L 9 5 L 1 8.5 z" fill="${color}"/>`
      + '</marker>'
    )).join('');

    const parts = [];
    if (standalone) {
      parts.push('<?xml version="1.0" encoding="UTF-8"?>\n');
    }
    parts.push(
      `<svg class="zl-seq-svg" xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" role="img" aria-label="${escAttr(model.title || 'Execution sequence diagram')}">`,
    );
    if (standalone) {
      parts.push(`<style>${buildStandaloneStyle(theme)}</style>`);
    }
    parts.push(`<defs>${markerDefs}</defs>`);
    if (standalone) {
      parts.push(`<rect x="0" y="0" width="${width}" height="${height}" fill="${pal.bg}"/>`);
    }

    // 1. Vertical dashed stems (drawn behind steps)
    parts.push('<g class="zl-seq-stems">');
    for (const l of lifelines) {
      const cx = xOf.get(l.id);
      const stemCls = l.kind === 'dynamic' ? 'zl-seq-life-stem zl-seq-stem-dynamic' : 'zl-seq-life-stem';
      parts.push(
        `<line class="${stemCls}" data-stem-for="${escAttr(l.id)}" x1="${cx}" y1="${HEADER_Y + HEADER_H}" x2="${cx}" y2="${stemEndY}"/>`,
      );
    }
    parts.push('</g>');

    // 2. Top lifeline header boxes
    parts.push('<g class="zl-seq-lifelines">');
    for (const l of lifelines) {
      const cx = xOf.get(l.id);
      const bx = cx - Math.floor(HEADER_W / 2);
      const clickable = Boolean(l.path);
      const tag = LIFE_TAG[l.kind] || 'NODE';
      const titleTip = `${l.label}${l.sublabel ? ' — ' + l.sublabel : ''}${clickable ? ' (Click to view source)' : ''}`;
      parts.push(
        `<g class="zl-seq-lifeline zl-seq-life-${escAttr(l.kind)}" data-lifeline-id="${escAttr(l.id)}" data-kind="${escAttr(l.kind)}" data-path="${escAttr(l.path || '')}" data-label="${escAttr(l.label)}" data-clickable="${clickable ? 'true' : 'false'}"${clickable ? ' tabindex="0" role="button"' : ''} aria-label="${escAttr(titleTip)}">`
        + `<title>${escHtml(titleTip)}</title>`
        + `<rect class="zl-seq-life-card" x="${bx}" y="${HEADER_Y}" width="${HEADER_W}" height="${HEADER_H}" rx="9"/>`
        + `<rect class="zl-seq-life-accent" x="${bx}" y="${HEADER_Y}" width="${HEADER_W}" height="4" rx="2"/>`
        + `<text class="zl-seq-life-tag" x="${bx + 10}" y="${HEADER_Y + 17}">${escHtml(tag)}</text>`
        + `<text class="zl-seq-life-name" x="${cx}" y="${HEADER_Y + 34}" text-anchor="middle">${escHtml(trunc(l.label, 20))}</text>`
        + `<text class="zl-seq-life-sub" x="${cx}" y="${HEADER_Y + 47}" text-anchor="middle">${escHtml(trunc(l.sublabel, 24))}</text>`
        + '</g>',
      );
      if (SHOW_FOOTER_CAPS) {
        const fy = stemEndY + 8;
        parts.push(
          `<g class="zl-seq-lifeline zl-seq-life-${escAttr(l.kind)}" data-lifeline-id="${escAttr(l.id)}" data-kind="${escAttr(l.kind)}" data-path="${escAttr(l.path || '')}" data-label="${escAttr(l.label)}" data-clickable="${clickable ? 'true' : 'false'}">`
          + `<rect class="zl-seq-life-card" x="${bx}" y="${fy}" width="${HEADER_W}" height="32" rx="7"/>`
          + `<text class="zl-seq-life-name" x="${cx}" y="${fy + 20}" text-anchor="middle">${escHtml(trunc(l.label, 20))}</text>`
          + '</g>',
        );
      }
    }
    parts.push('</g>');

    // 3. Ordered interaction steps & arrows
    parts.push('<g class="zl-seq-steps">');
    steps.forEach((st, idxPos) => {
      const fx = xOf.get(st.fromId);
      const tx = xOf.get(st.toId);
      if (fx === undefined || tx === undefined) return;
      const y = stepYs[idxPos];
      const stepNum = idxPos + 1;
      const same = st.fromId === st.toId;
      const dir = tx >= fx ? 1 : -1;
      const x1 = same ? fx : fx + dir * 6;
      const x2 = same ? fx + 6 : tx - dir * 8;
      const pathD = same
        ? `M ${fx} ${y - 6} C ${fx + 54} ${y - 6}, ${fx + 54} ${y + 18}, ${fx + 8} ${y + 18}`
        : `M ${x1} ${y} L ${x2} ${y}`;

      const pillText = trunc(st.label, 34);
      const pillW = Math.min(260, Math.max(76, pillText.length * 6.8 + 20));
      const pillH = 22;
      const midX = same ? fx + 54 : Math.round((fx + tx) / 2);
      const pillX = Math.max(8, Math.min(width - pillW - 8, Math.round(midX - pillW / 2)));
      const pillY = y - pillH - 6;

      const badgeX = same ? fx - 14 : (fx + dir * 20);
      const badgeY = y;
      const markerId = `zl-seq-arr-${st.kind || 'call'}`;
      const aria = `Step ${stepNum}: ${st.detail || st.label}`;
      const dynAttr = st.dynamicKind ? ` data-dynamic-kind="${escAttr(st.dynamicKind)}"` : '';
      const obsTargets = getObservedTargets(st);
      const obsAttr = obsTargets ? ` data-observed-targets="${escAttr(obsTargets.join(','))}"` : '';
      let obsChipSvg = '';
      if (obsTargets) {
        const hintLabel = trunc(`Prod targets: ${obsTargets.join(', ')}`, 38);
        const hintW = Math.min(268, Math.max(110, Math.round(hintLabel.length * 6.0 + 18)));
        const hintH = 18;
        const hintX = Math.max(8, Math.min(width - hintW - 8, Math.round(midX - hintW / 2)));
        const hintY = y + 7;
        obsChipSvg = `<g class="zl-seq-prod-hint">`
          + `<rect class="zl-seq-prod-hint-bg" x="${hintX}" y="${hintY}" width="${hintW}" height="${hintH}" rx="9"/>`
          + `<text class="zl-seq-prod-hint-txt" x="${hintX + Math.round(hintW / 2)}" y="${hintY + 12.5}" text-anchor="middle">${escHtml(hintLabel)}</text>`
          + '</g>';
      }

      parts.push(
        `<g class="zl-seq-step zl-seq-kind-${escAttr(st.kind)}" data-step-idx="${idxPos}" data-step-num="${stepNum}" data-kind="${escAttr(st.kind)}"${dynAttr}${obsAttr} data-left-path="${escAttr(st.leftPath || '')}" data-right-path="${escAttr(st.rightPath || '')}" data-target="${escAttr(st.target || '')}" tabindex="0" role="button" aria-label="${escAttr(aria)}">`
        + `<title>${escHtml(st.detail || st.label)}</title>`
        + `<path class="zl-seq-hit" d="${pathD}"/>`
        + `<path class="zl-seq-arrow" d="${pathD}" marker-end="url(#${escAttr(markerId)})"/>`
        + `<circle class="zl-seq-num-bg" cx="${badgeX}" cy="${badgeY}" r="10"/>`
        + `<text class="zl-seq-num-txt" x="${badgeX}" y="${badgeY + 3.5}" text-anchor="middle">${stepNum}</text>`
        + `<rect class="zl-seq-pill" x="${pillX}" y="${pillY}" width="${pillW}" height="${pillH}" rx="11"/>`
        + `<text class="zl-seq-pill-txt" x="${pillX + Math.round(pillW / 2)}" y="${pillY + 14.5}" text-anchor="middle">${escHtml(pillText)}</text>`
        + obsChipSvg
        + '</g>',
      );
    });
    parts.push('</g>');
    parts.push('</svg>');

    return {
      svg: parts.join(''),
      width,
      height,
      lifelineCount: lifelines.length,
      stepCount: steps.length,
    };
  }

  // ---------- Diagram Sync Emitter ----------
  let syncActive = false;
  function emitDiagramSync(detail) {
    if (typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') return;
    const payload = {
      active: Boolean(detail?.active),
      path: normalizePath(detail?.path || ''),
      fromPath: normalizePath(detail?.fromPath || ''),
      toPath: normalizePath(detail?.toPath || ''),
      target: String(detail?.target || ''),
      storeName: String(detail?.storeName || ''),
      kind: String(detail?.kind || ''),
    };
    syncActive = payload.active;
    const ev = typeof CustomEvent === 'function'
      ? new CustomEvent('zl-diagram-sync', { detail: payload })
      : { type: 'zl-diagram-sync', detail: payload };
    try { window.dispatchEvent(ev); } catch { /* ignore dispatch errors */ }
  }

  function clearDiagramSync() {
    if (!syncActive) return;
    emitDiagramSync({ active: false });
  }

  // ---------- Modal State & DOM ----------
  const MIN_ZOOM = 0.4;
  const MAX_ZOOM = 2.0;
  const ZOOM_STEP = 0.15;

  const state = {
    open: false,
    showDataIo: true,
    focusDynamics: false,
    zoom: 1,
    svgWidth: 0,
    svgHeight: 0,
    model: null,
    visibleSteps: [],
    visibleLifelines: [],
    lastOpts: {},
    prevFocus: null,
    fetchSeq: 0,
    liveCache: new Map(),
    lastGraphSha: (typeof window !== 'undefined' && window.FLOORPLAN_SERVER?.graphSha) || '',
    lastGraphRef: getGraph(),
  };

  function invalidateLiveCache() {
    state.liveCache.clear();
    state.lastGraphSha = (typeof window !== 'undefined' && window.FLOORPLAN_SERVER?.graphSha) || '';
    state.lastGraphRef = getGraph();
  }

  function ensureLiveCacheFresh() {
    const sha = (typeof window !== 'undefined' && window.FLOORPLAN_SERVER?.graphSha) || '';
    const g = getGraph();
    if (sha !== state.lastGraphSha || g !== state.lastGraphRef) {
      state.liveCache.clear();
      state.lastGraphSha = sha;
      state.lastGraphRef = g;
    }
  }

  let modal = null;
  let elDialog = null;
  let elTitle = null;
  let elModeBadge = null;
  let elDynPill = null;
  let elDynStrip = null;
  let elSubtitle = null;
  let elFlowSelect = null;
  let elIoToggle = null;
  let elZoomOut = null;
  let elZoomReset = null;
  let elZoomIn = null;
  let elZoomFit = null;
  let elExportBtn = null;
  let elCloseBtn = null;
  let elStage = null;
  let elCount = null;
  let elLegDynamic = null;
  let hoveredEl = null;
  let closeTimer = null;

  const handledEvents = new WeakSet();

  function ensureDom() {
    if (modal) return true;
    if (typeof document === 'undefined' || !document.body) return false;

    modal = document.createElement('div');
    modal.id = 'zl-sequence-modal';
    modal.hidden = true;
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    modal.setAttribute('aria-label', 'Execution sequence diagram');

    modal.innerHTML = [
      '<div class="zl-seq-dialog">',
      '  <header class="zl-seq-hdr">',
      '    <div class="zl-seq-title-wrap">',
      '      <div class="zl-seq-title-row">',
      '        <h2 class="zl-seq-title" id="zl-seq-title">Execution Sequence</h2>',
      '        <span class="zl-seq-mode-badge" id="zl-seq-mode-badge" data-mode="program">Program Flow</span>',
      '        <button type="button" class="zl-seq-dyn-pill" id="zl-seq-dyn-pill" hidden aria-pressed="false" aria-expanded="false" aria-controls="zl-seq-dyn-strip" title="Highlight runtime / dynamic boundaries and list jump targets"></button>',
      '      </div>',
      '      <div class="zl-seq-subtitle" id="zl-seq-subtitle"></div>',
      '    </div>',
      '    <div class="zl-seq-controls">',
      '      <select class="zl-seq-select" id="zl-seq-flow-select" aria-label="Select execution flow"></select>',
      '      <button type="button" class="zl-seq-btn" id="zl-seq-io-toggle" aria-pressed="true" title="Toggle datasets and DB2 table I/O steps">Show Data I/O</button>',
      '      <div class="zl-seq-zoom-group" role="group" aria-label="Diagram zoom">',
      '        <button type="button" class="zl-seq-btn zl-seq-zoom-btn" id="zl-seq-zout" title="Zoom out" aria-label="Zoom out">−</button>',
      '        <button type="button" class="zl-seq-btn zl-seq-zoom-pct" id="zl-seq-zreset" title="Reset zoom to 100%" aria-label="Reset zoom to 100%">100%</button>',
      '        <button type="button" class="zl-seq-btn zl-seq-zoom-btn" id="zl-seq-zin" title="Zoom in" aria-label="Zoom in">+</button>',
      '        <button type="button" class="zl-seq-btn zl-seq-zoom-btn" id="zl-seq-zfit" title="Fit diagram to view">Fit</button>',
      '      </div>',
      '      <button type="button" class="zl-seq-btn" id="zl-seq-export-btn" title="Download sequence diagram as SVG">Export SVG</button>',
      '      <button type="button" class="zl-seq-btn zl-seq-close" id="zl-seq-close-btn" aria-label="Close execution sequence diagram" title="Close (Esc)">×</button>',
      '    </div>',
      '  </header>',
      '  <div class="zl-seq-dyn-strip" id="zl-seq-dyn-strip" hidden role="region" aria-label="Runtime and dynamic boundaries"></div>',
      '  <div class="zl-seq-stage" id="zl-seq-stage"></div>',
      '  <footer class="zl-seq-foot">',
      '    <span class="zl-seq-foot-hint">Click any interaction arrow to open Dual-Pane Contract View · Click any lifeline to view source</span>',
      '    <span class="zl-seq-foot-meta">',
      '      <span id="zl-seq-count"></span>',
      '      <span class="zl-seq-legend" aria-hidden="true">',
      '        <span class="zl-seq-leg-item zl-seq-leg-exec"><i class="zl-seq-leg-line"></i>EXEC</span>',
      '        <span class="zl-seq-leg-item zl-seq-leg-call"><i class="zl-seq-leg-line"></i>CALL</span>',
      '        <span class="zl-seq-leg-item zl-seq-leg-read"><i class="zl-seq-leg-line dashed"></i>READ</span>',
      '        <span class="zl-seq-leg-item zl-seq-leg-write"><i class="zl-seq-leg-line"></i>WRITE</span>',
      '        <span class="zl-seq-leg-item zl-seq-leg-sql"><i class="zl-seq-leg-line"></i>SQL</span>',
      '        <span class="zl-seq-leg-item zl-seq-leg-dynamic" id="zl-seq-leg-dynamic" hidden><i class="zl-seq-leg-line dashed"></i>⚡ Runtime / Dynamic</span>',
      '      </span>',
      '    </span>',
      '  </footer>',
      '</div>',
    ].join('\n');

    document.body.appendChild(modal);

    elDialog = modal.querySelector('.zl-seq-dialog');
    elTitle = modal.querySelector('#zl-seq-title');
    elModeBadge = modal.querySelector('#zl-seq-mode-badge');
    elDynPill = modal.querySelector('#zl-seq-dyn-pill');
    elDynStrip = modal.querySelector('#zl-seq-dyn-strip');
    elSubtitle = modal.querySelector('#zl-seq-subtitle');
    elFlowSelect = modal.querySelector('#zl-seq-flow-select');
    elIoToggle = modal.querySelector('#zl-seq-io-toggle');
    elZoomOut = modal.querySelector('#zl-seq-zout');
    elZoomReset = modal.querySelector('#zl-seq-zreset');
    elZoomIn = modal.querySelector('#zl-seq-zin');
    elZoomFit = modal.querySelector('#zl-seq-zfit');
    elExportBtn = modal.querySelector('#zl-seq-export-btn');
    elCloseBtn = modal.querySelector('#zl-seq-close-btn');
    elStage = modal.querySelector('#zl-seq-stage');
    elCount = modal.querySelector('#zl-seq-count');
    elLegDynamic = modal.querySelector('#zl-seq-leg-dynamic');

    wireEvents();
    if (typeof window !== 'undefined' && window.ZL_UTIL?.bindDragPan) {
      window.ZL_UTIL.bindDragPan(elStage);
    }
    return true;
  }

  function applySequenceZoom(nextZoom, clientX, clientY, resetScroll = false) {
    const clamped = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, +Number(nextZoom).toFixed(2)));
    const prevZoom = state.zoom || 1;
    state.zoom = clamped;
    if (elZoomReset) elZoomReset.textContent = `${Math.round(clamped * 100)}%`;
    const svgEl = elStage?.querySelector?.('svg');
    if (!svgEl || typeof svgEl.setAttribute !== 'function' || !state.svgWidth || !state.svgHeight) return;
    const cs = typeof getComputedStyle === 'function' ? getComputedStyle(elStage) : null;
    const padX = Number.isFinite(parseFloat(cs?.paddingLeft)) ? parseFloat(cs.paddingLeft) : 20;
    const padY = Number.isFinite(parseFloat(cs?.paddingTop)) ? parseFloat(cs.paddingTop) : 16;
    const rect = typeof elStage.getBoundingClientRect === 'function' ? elStage.getBoundingClientRect() : null;
    const localX = rect && typeof clientX === 'number' ? clientX - rect.left : (elStage.clientWidth || 0) / 2;
    const localY = rect && typeof clientY === 'number' ? clientY - rect.top : (elStage.clientHeight || 0) / 2;
    const prevScaledW = Math.round(state.svgWidth * prevZoom);
    const prevOffX = Math.max(padX, Math.round(((elStage.clientWidth || 0) - prevScaledW) / 2));
    const docX = (elStage.scrollLeft + localX - prevOffX) / prevZoom;
    const docY = (elStage.scrollTop + localY - padY) / prevZoom;

    svgEl.setAttribute('width', String(Math.round(state.svgWidth * clamped)));
    svgEl.setAttribute('height', String(Math.round(state.svgHeight * clamped)));

    if (resetScroll) {
      elStage.scrollLeft = 0;
      elStage.scrollTop = 0;
    } else {
      const newScaledW = Math.round(state.svgWidth * clamped);
      const newOffX = Math.max(padX, Math.round(((elStage.clientWidth || 0) - newScaledW) / 2));
      elStage.scrollLeft = Math.max(0, Math.round(docX * clamped + newOffX - localX));
      elStage.scrollTop = Math.max(0, Math.round(docY * clamped + padY - localY));
    }
  }

  function contractKindForStep(step, left, right) {
    const k = String(step?.kind || '').toLowerCase();
    const eitherJcl = isJclFile(null, left) || isJclFile(null, right);
    if (k === 'call') return 'call';
    if (k === 'copy') return 'copy';
    if (k === 'exec') return eitherJcl ? 'jcl' : 'call';
    if (k === 'read' || k === 'write' || k === 'sql') {
      return eitherJcl ? 'jcl' : 'data';
    }
    if (k === 'jcl' || k === 'data' || k === 'auto') return k;
    return 'auto';
  }

  function openDynamicBoundary(dyn) {
    if (!dyn) return;
    const srcPath = normalizePath(dyn.sourcePath || '');
    if (srcPath && typeof window.ZL_OPEN_CODE === 'function') {
      close(false);
      window.ZL_OPEN_CODE(srcPath, {
        line: dyn.line || 1,
        context: `Runtime boundary · ${dyn.detail || dyn.target || 'Dynamic indirection'}`,
      });
    }
  }

  function openStepContract(step) {
    if (!step) return;
    if (step.kind === 'dynamic') {
      openDynamicBoundary({
        sourcePath: step.leftPath || step.rightPath || '',
        line: step.leftLine || step.rightLine || 1,
        detail: step.detail || step.label || step.target || '',
        target: step.target || '',
      });
      return;
    }
    const left = normalizePath(step.leftPath || '');
    const right = normalizePath(step.rightPath || '');
    if (left && right && typeof window.ZL_OPEN_CONTRACT === 'function') {
      close(false);
      window.ZL_OPEN_CONTRACT({
        leftPath: left,
        rightPath: right,
        kind: contractKindForStep(step, left, right),
        target: step.target || '',
        leftLine: step.leftLine || 0,
        rightLine: step.rightLine || 0,
        title: step.label || '',
      });
      return;
    }
    const single = left || right;
    if (single && typeof window.ZL_OPEN_CODE === 'function') {
      close(false);
      window.ZL_OPEN_CODE(single, {
        line: (left ? step.leftLine : step.rightLine) || 1,
        context: step.detail || step.label || '',
      });
    }
  }

  function openLifelineSource(life) {
    if (!life || !life.path) return;
    if (typeof window.ZL_OPEN_CODE === 'function') {
      close(false);
      window.ZL_OPEN_CODE(life.path, { line: 1, context: life.label || '' });
    }
  }

  function setHovered(targetEl, syncDetail) {
    if (hoveredEl && hoveredEl !== targetEl) {
      hoveredEl.classList?.remove('is-hovered');
    }
    hoveredEl = targetEl || null;
    if (hoveredEl) {
      hoveredEl.classList?.add('is-hovered');
      emitDiagramSync({ ...syncDetail, active: true });
    } else {
      clearDiagramSync();
    }
  }

  function buildStepSyncDetail(step) {
    const lifeById = new Map((state.model?.lifelines || []).map((l) => [l.id, l]));
    const fromLife = lifeById.get(step.fromId);
    const toLife = lifeById.get(step.toId);
    const storeName = (toLife && STORE_LIFE_KINDS.has(toLife.kind))
      ? toLife.label
      : ((fromLife && STORE_LIFE_KINDS.has(fromLife.kind)) ? fromLife.label : '');
    return {
      path: step.leftPath || step.rightPath || '',
      fromPath: step.leftPath || '',
      toPath: step.rightPath || '',
      target: step.target || '',
      storeName,
      kind: step.kind || '',
    };
  }

  function syncDynamicsFocusUi() {
    const dynamics = Array.isArray(state.model?.dynamics) ? state.model.dynamics : [];
    const active = state.focusDynamics && dynamics.length > 0;
    if (elDynPill) {
      elDynPill.setAttribute('aria-pressed', active ? 'true' : 'false');
      elDynPill.setAttribute('aria-expanded', active ? 'true' : 'false');
    }
    if (elDynStrip) {
      elDynStrip.hidden = !active;
    }
    if (elStage && elStage.classList) {
      elStage.classList.toggle('is-dyn-focus', active);
    }
  }

  function wireEvents() {
    elCloseBtn.addEventListener('click', () => close(true));

    modal.addEventListener('click', (e) => {
      if (e.target === modal) close(true);
    });

    elFlowSelect.addEventListener('change', () => {
      const nextId = elFlowSelect.value || '';
      if (!nextId) return;
      loadFlow({ ...state.lastOpts, flowId: nextId });
    });

    elIoToggle.addEventListener('click', () => {
      state.showDataIo = !state.showDataIo;
      elIoToggle.setAttribute('aria-pressed', state.showDataIo ? 'true' : 'false');
      renderCurrent();
    });

    if (elDynPill) {
      elDynPill.addEventListener('click', () => {
        const dynamics = Array.isArray(state.model?.dynamics) ? state.model.dynamics : [];
        if (!dynamics.length) return;
        state.focusDynamics = !state.focusDynamics;
        syncDynamicsFocusUi();
      });
    }

    if (elDynStrip) {
      elDynStrip.addEventListener('click', (e) => {
        const target = e.target;
        if (!target || typeof target.closest !== 'function') return;
        const chip = target.closest('.zl-seq-dyn-chip');
        if (!chip) return;
        const idx = Number(chip.getAttribute?.('data-dyn-idx') ?? chip.dataset?.dynIdx);
        const dynamics = Array.isArray(state.model?.dynamics) ? state.model.dynamics : [];
        const dyn = Number.isFinite(idx) ? dynamics[idx] : null;
        if (dyn) openDynamicBoundary(dyn);
      });
    }

    if (elZoomOut) {
      elZoomOut.addEventListener('click', () => applySequenceZoom((state.zoom || 1) - ZOOM_STEP));
    }
    if (elZoomIn) {
      elZoomIn.addEventListener('click', () => applySequenceZoom((state.zoom || 1) + ZOOM_STEP));
    }
    if (elZoomReset) {
      elZoomReset.addEventListener('click', () => applySequenceZoom(1));
    }
    if (elZoomFit) {
      elZoomFit.addEventListener('click', () => {
        if (!state.svgWidth || !state.svgHeight || !elStage) return;
        const fit = Math.min(
          ((elStage.clientWidth || 800) - 40) / state.svgWidth,
          ((elStage.clientHeight || 500) - 32) / state.svgHeight,
        );
        applySequenceZoom(Math.max(MIN_ZOOM, Math.min(1, fit)), undefined, undefined, true);
      });
    }

    elStage.addEventListener('wheel', (e) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      const factor = Math.max(0.75, Math.min(1.33, Math.exp(-e.deltaY * 0.0022)));
      applySequenceZoom((state.zoom || 1) * factor, e.clientX, e.clientY);
    }, { passive: false });

    elExportBtn.addEventListener('click', () => exportCurrentSvg());

    const activateStageTarget = (target) => {
      if (!target || typeof target.closest !== 'function') return;
      const stepEl = target.closest('.zl-seq-step');
      if (stepEl) {
        const idx = Number(stepEl.getAttribute?.('data-step-idx') ?? stepEl.dataset?.stepIdx);
        const step = Number.isFinite(idx) ? state.visibleSteps[idx] : null;
        if (step) openStepContract(step);
        return;
      }
      const lifeEl = target.closest('.zl-seq-lifeline');
      if (lifeEl) {
        const lid = lifeEl.getAttribute?.('data-lifeline-id') ?? lifeEl.dataset?.lifelineId ?? '';
        const life = state.visibleLifelines.find((l) => l.id === lid);
        if (life && life.path) openLifelineSource(life);
      }
    };

    elStage.addEventListener('click', (e) => activateStageTarget(e.target));

    elStage.addEventListener('keydown', (e) => {
      if (e.key !== 'Enter' && e.key !== ' ') return;
      const target = e.target;
      if (!target || typeof target.closest !== 'function') return;
      if (target.closest('.zl-seq-step') || target.closest('.zl-seq-lifeline')) {
        e.preventDefault?.();
        activateStageTarget(target);
      }
    });

    const handleHoverIn = (e) => {
      const target = e.target;
      if (!target || typeof target.closest !== 'function') return;
      const stepEl = target.closest('.zl-seq-step');
      if (stepEl) {
        const idx = Number(stepEl.getAttribute?.('data-step-idx') ?? stepEl.dataset?.stepIdx);
        const step = Number.isFinite(idx) ? state.visibleSteps[idx] : null;
        if (step) setHovered(stepEl, buildStepSyncDetail(step));
        return;
      }
      const lifeEl = target.closest('.zl-seq-lifeline');
      if (lifeEl) {
        const lid = lifeEl.getAttribute?.('data-lifeline-id') ?? lifeEl.dataset?.lifelineId ?? '';
        const life = state.visibleLifelines.find((l) => l.id === lid);
        if (life) {
          setHovered(lifeEl, {
            path: life.path || '',
            fromPath: life.path || '',
            toPath: '',
            target: life.label || '',
            storeName: STORE_LIFE_KINDS.has(life.kind) ? life.label : '',
            kind: life.kind || '',
          });
        }
      }
    };

    const handleHoverOut = (e) => {
      const related = e.relatedTarget;
      if (hoveredEl && related && typeof hoveredEl.contains === 'function' && hoveredEl.contains(related)) {
        return;
      }
      if (hoveredEl) setHovered(null, null);
    };

    elStage.addEventListener('mouseover', handleHoverIn);
    elStage.addEventListener('focusin', handleHoverIn);
    elStage.addEventListener('mouseout', handleHoverOut);
    elStage.addEventListener('mouseleave', () => {
      if (hoveredEl) setHovered(null, null);
    });
    elStage.addEventListener('focusout', handleHoverOut);

    // Bubble-phase guard so keys inside modal never reach map hotkeys
    modal.addEventListener('keydown', (e) => {
      if (state.open) e.stopPropagation?.();
    });
  }

  function renderCurrent() {
    if (!ensureDom() || !state.model) return;
    const m = state.model;

    elTitle.textContent = m.title || 'Execution Sequence';
    elSubtitle.textContent = m.subtitle || '';
    elModeBadge.textContent = MODE_LABELS[m.mode] || 'Execution Flow';
    elModeBadge.setAttribute('data-mode', m.mode || 'program');

    // Runtime / Dynamic callout pill & collapsible summary strip
    const dynamics = Array.isArray(m.dynamics) ? m.dynamics : [];
    const hasDynamics = dynamics.length > 0;
    if (!hasDynamics) state.focusDynamics = false;
    if (elDynPill) {
      elDynPill.hidden = !hasDynamics;
      if (hasDynamics) {
        elDynPill.textContent = `⚡ ${dynamics.length} runtime ${dynamics.length === 1 ? 'boundary' : 'boundaries'}`;
      }
    }
    if (elDynStrip) {
      elDynStrip.innerHTML = hasDynamics
        ? dynamics.map((d, idxPos) => {
          const lbl = formatDynamicLabel(d.kind, d.target);
          const loc = `${d.sourceLabel || stemOf(d.sourcePath) || 'Source'}${d.line ? `:${d.line}` : ''}`;
          const tip = `${d.detail || lbl}${d.sourcePath ? ` — ${d.sourcePath}${d.line ? `:${d.line}` : ''}` : ''}`;
          const obsHtml = Array.isArray(d.observedTargets) && d.observedTargets.length
            ? `<span class="zl-seq-prod-chip">Prod targets: ${escHtml(d.observedTargets.join(', '))}</span>`
            : '';
          return `<button type="button" class="zl-seq-dyn-chip" data-dyn-idx="${idxPos}" data-kind="${escAttr(d.kind)}" title="${escAttr(tip)}">`
            + `<span class="zl-seq-dyn-chip-lbl">${escHtml(lbl)}</span>`
            + `<span class="zl-seq-dyn-chip-loc">${escHtml(loc)}</span>`
            + obsHtml
            + '</button>';
        }).join('')
        : '';
    }
    if (elLegDynamic) {
      elLegDynamic.hidden = !hasDynamics;
    }

    // Flow switcher <select>
    const flowOpts = Array.isArray(m.flows) ? m.flows : [];
    elFlowSelect.innerHTML = flowOpts.length
      ? flowOpts.map((f) => (
        `<option value="${escAttr(f.id)}"${f.id === m.activeFlowId ? ' selected' : ''}>${escHtml(f.label)}</option>`
      )).join('')
      : '<option value="">No flows available</option>';
    elFlowSelect.value = m.activeFlowId || (flowOpts[0]?.id || '');
    elFlowSelect.disabled = flowOpts.length <= 1;

    elIoToggle.setAttribute('aria-pressed', state.showDataIo ? 'true' : 'false');

    const filtered = filterModelForView(m, state.showDataIo);
    state.visibleLifelines = filtered.lifelines;
    state.visibleSteps = filtered.steps;

    const rendered = renderSequenceSvg(m, { showDataIo: state.showDataIo, standalone: false });
    state.svgWidth = rendered.width || 0;
    state.svgHeight = rendered.height || 0;
    const hasSvg = Boolean(rendered.svg);
    if (!hasSvg) {
      elStage.innerHTML = '<div class="zl-seq-empty">No execution steps found for this selection.</div>';
      elExportBtn.disabled = true;
    } else {
      elStage.innerHTML = rendered.svg;
      elExportBtn.disabled = false;
      if (state.zoom !== 1) applySequenceZoom(state.zoom);
      else if (elZoomReset) elZoomReset.textContent = '100%';
    }
    for (const zb of [elZoomOut, elZoomReset, elZoomIn, elZoomFit]) {
      if (zb) zb.disabled = !hasSvg;
    }

    syncDynamicsFocusUi();

    elCount.textContent = `${rendered.stepCount} ${rendered.stepCount === 1 ? 'step' : 'steps'} · ${rendered.lifelineCount} ${rendered.lifelineCount === 1 ? 'lifeline' : 'lifelines'}`;
  }

  function exportCurrentSvg() {
    if (!state.model) return '';
    const rendered = renderSequenceSvg(state.model, {
      showDataIo: state.showDataIo,
      standalone: true,
      theme: activeTheme(),
    });
    if (!rendered.svg) return '';
    const slug = String(state.model.activeFlowId || state.model.title || 'sequence')
      .replace(/[^A-Za-z0-9._-]+/g, '-')
      .replace(/^-+|-+$/g, '') || 'sequence';
    const filename = `sequence-${slug}.svg`;
    if (typeof window !== 'undefined' && typeof Blob !== 'undefined' && typeof window.ZL_UTIL?.downloadBlob === 'function') {
      const blob = new Blob([rendered.svg], { type: 'image/svg+xml;charset=utf-8' });
      window.ZL_UTIL.downloadBlob(blob, filename);
    } else if (typeof window !== 'undefined' && typeof window.ZL_UTIL?.downloadDataUrl === 'function') {
      window.ZL_UTIL.downloadDataUrl('data:image/svg+xml;charset=utf-8,' + encodeURIComponent(rendered.svg), filename);
    } else if (typeof document !== 'undefined' && document.body) {
      const a = document.createElement('a');
      a.href = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(rendered.svg);
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
    }
    return rendered.svg;
  }

  function buildMergedLiveAnalyses(o) {
    const merged = new Map(state.liveCache);
    const extra = o?.liveAnalyses || o?.liveAnalysisByPath;
    if (extra instanceof Map) {
      for (const [k, v] of extra.entries()) {
        const norm = normalizePath(k);
        if (norm && v) merged.set(norm, v);
      }
    } else if (extra && typeof extra === 'object') {
      for (const [k, v] of Object.entries(extra)) {
        const norm = normalizePath(k);
        if (norm && v) merged.set(norm, v);
      }
    }
    return merged;
  }

  const MAX_ENRICH_PROGRAMS = 6;

  function collectEnrichPaths(model) {
    if (!model) return [];
    const out = [];
    const seen = new Set();
    const add = (raw) => {
      const p = normalizePath(raw);
      if (!p || seen.has(p)) return;
      seen.add(p);
      out.push(p);
    };
    if (model.mode === 'jcl' && model._jclPath) {
      add(model._jclPath);
    } else if (model._rootPath) {
      add(model._rootPath);
    }
    let pgmCount = 0;
    for (const life of Array.isArray(model.lifelines) ? model.lifelines : []) {
      if (!life || life.kind !== 'program' || !life.path) continue;
      const p = normalizePath(life.path);
      if (!p || seen.has(p)) continue;
      if (pgmCount >= MAX_ENRICH_PROGRAMS) break;
      pgmCount += 1;
      add(p);
    }
    return out;
  }

  async function fetchSourceAnalysis(normPath, server) {
    const url = `/api/source?path=${encodeURIComponent(normPath)}&outline=1`;
    try {
      let payload = null;
      if (typeof window.ZL_UTIL?.apiFetch === 'function') {
        payload = await window.ZL_UTIL.apiFetch(url);
      } else if (typeof fetch === 'function') {
        const headers = server.token ? { 'X-Floorplan-Token': server.token } : {};
        const res = await fetch(url, { headers, cache: 'no-store' });
        if (res.ok) payload = await res.json();
      }
      return payload && payload.analysis ? payload.analysis : null;
    } catch {
      return null;
    }
  }

  async function maybeEnrichFlow(model, opts, reqSeq) {
    if (!model) return;
    ensureLiveCacheFresh();
    const server = typeof window !== 'undefined' ? window.FLOORPLAN_SERVER : null;
    if (!server || server.source !== true) return;
    const flowId = model.activeFlowId;
    const primaryPath = normalizePath(model.mode === 'jcl' ? model._jclPath : model._rootPath);

    const fetchMissing = async (paths) => {
      const missing = paths.filter((p) => !state.liveCache.has(p));
      if (!missing.length) return false;
      const results = await Promise.all(
        missing.map(async (p) => [p, await fetchSourceAnalysis(p, server)]),
      );
      if (state.fetchSeq !== reqSeq) return false;
      let added = false;
      for (const [p, analysis] of results) {
        if (analysis) {
          state.liveCache.set(p, analysis);
          added = true;
        }
      }
      return added;
    };

    const rebuildWithCache = () => {
      if (!state.open || state.fetchSeq !== reqSeq || state.model?.activeFlowId !== flowId) return false;
      const liveAnalyses = buildMergedLiveAnalyses(opts);
      const primaryAnalysis = (primaryPath && liveAnalyses.get(primaryPath)) || opts?.liveAnalysis || null;
      const nextOpts = { ...opts, flowId, liveAnalyses };
      if (primaryAnalysis) nextOpts.liveAnalysis = primaryAnalysis;
      state.model = buildSequenceModel(getGraph(), nextOpts);
      renderCurrent();
      return true;
    };

    const initialPaths = collectEnrichPaths(model);
    if (!initialPaths.length) return;
    const fetchedInitial = await fetchMissing(initialPaths);
    if (state.fetchSeq !== reqSeq) return;
    if (!fetchedInitial) return;
    if (!rebuildWithCache()) return;

    // If live JCL analysis.steps revealed new participating programs, enrich those too (bounded)
    const discoveredPaths = collectEnrichPaths(state.model);
    const fetchedDiscovered = await fetchMissing(discoveredPaths);
    if (fetchedDiscovered) rebuildWithCache();
  }

  function loadFlow(opts) {
    ensureLiveCacheFresh();
    const o = opts && typeof opts === 'object' ? opts : {};
    const prevFlowId = state.model?.activeFlowId || '';
    state.lastOpts = { ...o };
    const liveAnalyses = buildMergedLiveAnalyses(o);
    const cachedAnalysis = o.liveAnalysis || (o.path && liveAnalyses.get(normalizePath(o.path))) || null;
    const modelOpts = { ...o, liveAnalyses };
    if (cachedAnalysis) modelOpts.liveAnalysis = cachedAnalysis;
    state.model = buildSequenceModel(getGraph(), modelOpts);
    if (state.model.activeFlowId !== prevFlowId) {
      state.focusDynamics = false;
      state.zoom = 1;
    }
    renderCurrent();

    if (collectEnrichPaths(state.model).length) {
      const reqSeq = ++state.fetchSeq;
      maybeEnrichFlow(state.model, o, reqSeq);
    }
  }

  function handleRefresh(ev) {
    const st = ev && ev.detail && ev.detail.state;
    if (st && st !== 'idle') return;
    invalidateLiveCache();
    state.fetchSeq += 1;
    if (hoveredEl) {
      hoveredEl.classList?.remove('is-hovered');
      hoveredEl = null;
      clearDiagramSync();
    }
    if (state.open) {
      const reloadOpts = { ...state.lastOpts };
      delete reloadOpts.liveAnalysis;
      delete reloadOpts.liveAnalyses;
      delete reloadOpts.liveAnalysisByPath;
      if (state.model?.activeFlowId && !reloadOpts.flowId) {
        reloadOpts.flowId = state.model.activeFlowId;
      }
      loadFlow(reloadOpts);
    }
  }

  // ---------- Open / Close / Keyboard Focus Trap ----------
  function open(opts) {
    if (!ensureDom()) return null;
    const o = opts && typeof opts === 'object' ? opts : {};
    if (closeTimer !== null) {
      clearTimeout(closeTimer);
      closeTimer = null;
    }
    if (!state.open) {
      state.prevFocus = o.triggerEl || (typeof document !== 'undefined' ? document.activeElement : null);
    }
    state.open = true;
    modal.classList?.remove?.('is-closing');
    modal.hidden = false;
    if (typeof document !== 'undefined') {
      document.body?.classList?.add?.('zl-seq-scroll-lock');
    }
    const reduced = typeof window !== 'undefined' && Boolean(window.ZL_UTIL?.prefersReducedMotion?.());
    if (typeof requestAnimationFrame === 'function' && !reduced) {
      requestAnimationFrame(() => { if (state.open) modal?.classList?.add?.('is-open'); });
    } else {
      modal.classList?.add?.('is-open');
    }
    loadFlow(o);
    try {
      if (elFlowSelect && !elFlowSelect.disabled) elFlowSelect.focus();
      else if (elCloseBtn) elCloseBtn.focus();
    } catch { /* ignore focus errors */ }
    return state.model;
  }

  function close(restoreFocus = true) {
    if (!state.open) return;
    state.open = false;
    state.focusDynamics = false;
    if (closeTimer !== null) {
      clearTimeout(closeTimer);
      closeTimer = null;
    }
    if (hoveredEl) {
      hoveredEl.classList?.remove('is-hovered');
      hoveredEl = null;
    }
    clearDiagramSync();
    if (typeof document !== 'undefined') {
      document.body?.classList?.remove?.('zl-seq-scroll-lock');
    }
    if (modal) {
      modal.classList?.remove?.('is-open');
      const reduced = typeof window !== 'undefined' && Boolean(window.ZL_UTIL?.prefersReducedMotion?.());
      if (typeof requestAnimationFrame === 'function' && !reduced && !modal.hidden) {
        modal.classList?.add?.('is-closing');
        closeTimer = setTimeout(() => {
          closeTimer = null;
          if (!state.open && modal) {
            modal.hidden = true;
            modal.classList?.remove?.('is-closing');
          }
        }, 190);
      } else {
        modal.hidden = true;
        modal.classList?.remove?.('is-closing');
      }
    }
    const prev = state.prevFocus;
    state.prevFocus = null;
    if (restoreFocus && prev && typeof prev.focus === 'function' && prev.isConnected !== false) {
      try { prev.focus(); } catch { /* ignore focus errors */ }
    }
  }

  function isOpen() {
    return state.open;
  }

  function getFocusableControls() {
    if (!elDialog || typeof elDialog.querySelectorAll !== 'function') return [];
    const nodes = elDialog.querySelectorAll(
      'button:not([disabled]), select:not([disabled]), input:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])',
    );
    return [...nodes].filter((el) => {
      if (el.hidden || el.disabled) return false;
      if (typeof el.closest === 'function' && el.closest('[hidden]')) return false;
      let cur = el.parentNode;
      while (cur && cur !== elDialog) {
        if (cur.hidden) return false;
        cur = cur.parentNode;
      }
      return true;
    });
  }

  function handleKeydown(e) {
    if (!state.open) return false;
    if (!e) return false;
    if (handledEvents.has(e)) return true;

    const key = e.key;
    if (key === 'Escape') {
      e.preventDefault?.();
      e.stopImmediatePropagation?.();
      handledEvents.add(e);
      close(true);
      return true;
    }

    if (key === 'Tab') {
      const focusables = getFocusableControls();
      if (!focusables.length) return false;
      e.preventDefault?.();
      e.stopImmediatePropagation?.();
      handledEvents.add(e);
      const active = typeof document !== 'undefined' ? document.activeElement : null;
      const curIdx = focusables.indexOf(active);
      let nextIdx = 0;
      if (curIdx < 0) nextIdx = e.shiftKey ? focusables.length - 1 : 0;
      else nextIdx = (curIdx + (e.shiftKey ? -1 : 1) + focusables.length) % focusables.length;
      try { focusables[nextIdx].focus(); } catch { /* ignore focus errors */ }
      return true;
    }

    return false;
  }

  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('keydown', (e) => {
      handleKeydown(e);
    }, true);
    window.addEventListener('zl-refresh', handleRefresh);
  }

  // Mount DOM eagerly if body already exists so tests and screen readers find it cleanly
  ensureDom();

  // ---------- Public Global API ----------
  if (typeof window !== 'undefined') {
    window.ZL_OPEN_SEQUENCE = (opts) => open(opts || {});
    window.ZL_SEQUENCE_VIEW = Object.freeze({
      open: (opts) => open(opts || {}),
      close,
      isOpen,
      handleKeydown,
      buildSequenceModel,
      _internal: Object.freeze({
        renderSequenceSvg,
        filterModelForView,
        exportCurrentSvg,
        openStepContract,
        openDynamicBoundary,
        openLifelineSource,
        getState: () => ({
          open: state.open,
          showDataIo: state.showDataIo,
          focusDynamics: state.focusDynamics,
          activeFlowId: state.model?.activeFlowId || '',
          mode: state.model?.mode || '',
          stepCount: state.visibleSteps.length,
          lifelineCount: state.visibleLifelines.length,
          dynamicCount: (state.model?.dynamics || []).length,
        }),
      }),
    });
  }
})();
