// lucille: Shared Floorplan Relationship Engine — lazy-indexed reverse callers,
// includers, entry-point reachability, domain dossiers, resource lookup,
// shortest-path finder, and 1-2 hop SVG neighborhood diagrams.
// Exposed on window.ZL_SHELL.rel and window.ZL_REL (zero DOM side effects).
(() => {
  'use strict';

  const S = window.ZL_SHELL;
  if (!S) return;

  const escHtml = (s) => (typeof S.h === 'function'
    ? S.h(s)
    : String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;'));
  const escAttr = (s) => (typeof S.hk === 'function' ? S.hk(s) : escHtml(s));

  const CALL_LINK_KINDS = new Set(['call', 'exec', 'run', 'link', 'xctl', 'step']);
  const INCLUDE_LINK_KINDS = new Set(['include', 'copy', 'uses', 'import', 'macro', 'proc']);
  const DATA_LINK_KINDS = new Set(['read', 'reads', 'write', 'writes', 'update', 'updates', 'delete', 'deletes', 'create', 'creates', 'data', 'access', 'db2', 'ims', 'vsam', 'cics', 'mq']);

  const KIND_STYLE = {
    program: { stroke: '#babbf1', fill: 'rgba(186, 187, 241, 0.14)', tag: 'PROG' },
    copybook: { stroke: '#99d1db', fill: 'rgba(153, 209, 219, 0.14)', tag: 'COPY' },
    jcl: { stroke: '#ef9f76', fill: 'rgba(239, 159, 118, 0.14)', tag: 'JCL' },
    batch: { stroke: '#ef9f76', fill: 'rgba(239, 159, 118, 0.16)', tag: 'BATCH' },
    resource: { stroke: '#a6d189', fill: 'rgba(166, 209, 137, 0.14)', tag: 'DATA' },
    transaction: { stroke: '#ca9ee6', fill: 'rgba(202, 158, 230, 0.16)', tag: 'TRAN' },
    screen: { stroke: '#8caaee', fill: 'rgba(140, 170, 238, 0.15)', tag: 'SCRN' },
    domain: { stroke: '#e5c890', fill: 'rgba(229, 200, 144, 0.15)', tag: 'AREA' },
    definition: { stroke: '#81c8be', fill: 'rgba(129, 200, 190, 0.14)', tag: 'DEF' },
  };

  function normPath(p) {
    return String(p || '').replace(/^f:/, '').trim();
  }

  function baseName(p) {
    const clean = normPath(p);
    return clean ? clean.split('/').pop() || clean : '';
  }

  function stemOf(p) {
    const base = baseName(p);
    return base.replace(/\.[^.]+$/, '').toUpperCase();
  }

  function langOfFile(f) {
    if (!f) return '';
    const k = String(f.l || f.lang || f.kind || f.k || '').toUpperCase();
    if (f.kind === 'copybook' || k === 'COPYBOOK' || /\.(cpy|copy|inc)$/i.test(f.p || '')) return 'COPYBOOK';
    if (k === 'BMS' || /\.bms$/i.test(f.p || '')) return 'BMS';
    if (k === 'MFS' || /\.mfs$/i.test(f.p || '')) return 'MFS';
    if (k === 'COBOL' || /\.(cbl|cob)$/i.test(f.p || '')) return 'COBOL';
    if (k === 'ASM' || k === 'HLASM' || /\.(asm|mac|s)$/i.test(f.p || '')) return 'ASM';
    if (k === 'PLI' || k === 'PL/I' || /\.(pli|pl1)$/i.test(f.p || '')) return 'PL/I';
    if (k === 'JCL' || /\.(jcl|proc|prc)$/i.test(f.p || '')) return 'JCL';
    return k || 'OTHER';
  }

  function entityKindOfFile(f) {
    if (!f) return 'program';
    const fk = String(f.kind || '').toLowerCase();
    const lang = langOfFile(f);
    if (fk === 'copybook' || lang === 'COPYBOOK' || /\.(cpy|copy|inc|mac)$/i.test(f.p || '')) return 'copybook';
    if (fk === 'job' || fk === 'proc' || lang === 'JCL') return 'jcl';
    if (fk === 'bms' || fk === 'mfs' || lang === 'BMS' || lang === 'MFS') return 'screen';
    if (fk === 'ddl' || fk === 'dbd' || fk === 'psb' || fk === 'csd' || fk === 'definition') return 'definition';
    return 'program';
  }

  function mergeLines(existing, incoming) {
    const set = new Set(Array.isArray(existing) ? existing : []);
    if (Array.isArray(incoming)) {
      for (const raw of incoming) {
        const n = parseInt(raw, 10);
        if (Number.isFinite(n) && n > 0) set.add(n);
      }
    }
    return [...set].sort((a, b) => a - b);
  }

  function stripResPrefix(raw) {
    return String(raw || '')
      .trim()
      .replace(/^n:/i, '')
      .replace(/^res:/i, '')
      .replace(/^ext\.[^.]+\./i, '')
      .replace(/^dr\.[^.]+\./i, '')
      .trim();
  }

  function cleanResourceEntityId(item) {
    if (!item) return '';
    const raw = String(item.id || '').trim();
    if (raw && raw !== 'n:' && raw !== 'res:') return raw;
    const nm = String(item.name || '').trim();
    return nm ? 'res:' + nm : '';
  }

  function truncLabel(s, maxLen) {
    const str = String(s || '');
    if (str.length <= maxLen) return str;
    return str.slice(0, Math.max(1, maxLen - 1)) + '…';
  }

  let cache = null;

  function buildIndex() {
    const SC = S.SC || window.Floorplan || {};
    const G = S.G || SC.graph || {};
    const files = Array.isArray(S.files) ? S.files : (G.files || []);
    const nodes = Array.isArray(S.nodes) ? S.nodes : (G.nodes || []);
    const links = Array.isArray(S.links) ? S.links : (G.links || []);
    const routes = Array.isArray(S.routes) ? S.routes : (G.routes || []);
    const screens = Array.isArray(S.screens) ? S.screens : (G.screens || []);
    const datasets = Array.isArray(S.datasets) ? S.datasets : (G.datasets || []);
    const devres = Array.isArray(G.devres) ? G.devres : [];
    const codeMap = (S.codeMap && typeof S.codeMap === 'object') ? S.codeMap : (G.code || {});
    const flowById = S.flowById instanceof Map ? S.flowById : new Map();
    const uniqueFlows = Array.isArray(S.uniqueFlows)
      ? S.uniqueFlows
      : [...(G.flows || []), ...(G.more_flows || [])];
    const batchFlows = typeof S.getDeduplicatedBatchFlows === 'function'
      ? S.getDeduplicatedBatchFlows()
      : uniqueFlows.filter((fl) => fl && /^(job\.|chain\.|all\.job\.)/.test(fl.id || ''));
    const resItems = typeof S.resourceItems === 'function' ? S.resourceItems() : [];

    // File indexes
    const fileByPath = new Map();
    const filesByName = new Map();
    const addFileName = (key, f) => {
      if (!key) return;
      const up = String(key).toUpperCase();
      if (!filesByName.has(up)) filesByName.set(up, []);
      const arr = filesByName.get(up);
      if (!arr.includes(f)) arr.push(f);
    };
    for (const f of files) {
      if (!f || !f.p) continue;
      fileByPath.set(f.p, f);
      if (f.name) addFileName(f.name, f);
      addFileName(baseName(f.p), f);
      addFileName(stemOf(f.p), f);
    }

    function resolveFileTarget(targetPath, nameHint, preferKind) {
      const clean = normPath(targetPath);
      if (clean && fileByPath.has(clean)) return clean;
      const candidates = [];
      const tryKeys = [];
      if (clean) {
        tryKeys.push(baseName(clean).toUpperCase());
        tryKeys.push(stemOf(clean));
      }
      if (nameHint) {
        const raw = String(nameHint).trim().toUpperCase();
        tryKeys.push(raw);
        tryKeys.push(stemOf(raw));
      }
      const seen = new Set();
      for (const k of tryKeys) {
        for (const f of filesByName.get(k) || []) {
          if (!seen.has(f.p)) {
            seen.add(f.p);
            candidates.push(f);
          }
        }
      }
      if (!candidates.length) return '';
      if (candidates.length === 1 || !preferKind) return candidates[0].p;
      const matched = candidates.find((f) => entityKindOfFile(f) === preferKind);
      return (matched || candidates[0]).p;
    }

    // Node & Domain indexes
    const nodeById = new Map();
    const nodeParent = new Map();
    const nodeByDataset = new Map();
    for (const n of nodes) {
      if (!n || !n.id) continue;
      nodeById.set(n.id, n);
      if (n.parent) nodeParent.set(n.id, n.parent);
      if (n.dataset) nodeByDataset.set(String(n.dataset).toUpperCase(), n);
    }
    const topAreaNodes = nodes.filter((n) => n && n.id && n.id.startsWith('area.') && !n.parent);
    const areaNodes = topAreaNodes.length
      ? topAreaNodes
      : nodes.filter((n) => n && n.id && n.id.startsWith('area.'));
    const domainNodes = areaNodes.length
      ? areaNodes
      : nodes.filter((n) => n && n.id && !n.parent && !n.id.startsWith('ext.'));
    const domainNodeById = new Map(domainNodes.map((n) => [n.id, n]));

    function domainOfPath(rawPath) {
      const p = normPath(rawPath);
      if (!p) return null;
      const f = fileByPath.get(p);
      let cur = String(f?.n || f?.parent || '').replace(/^n:/, '');
      if (!cur) {
        const fileNode = nodeById.get('f:' + p) || nodeById.get(p);
        if (fileNode) cur = fileNode.parent || fileNode.id;
      }
      if (!cur) return null;
      let guard = 0;
      let top = cur;
      let highestArea = null;
      while (cur && guard++ < 12) {
        if (cur.startsWith('area.') && nodeById.has(cur)) {
          highestArea = nodeById.get(cur);
        }
        top = cur;
        cur = nodeParent.get(cur) || '';
      }
      const domNode = (highestArea && domainNodeById.get(highestArea.id))
        || highestArea
        || domainNodeById.get(top)
        || (top && !top.startsWith('ext.') ? nodeById.get(top) : null);
      if (!domNode) return null;
      return {
        id: domNode.id,
        label: domNode.label || domNode.id,
        summary: domNode.summary || domNode.d || domNode.description || '',
      };
    }

    // Resource lookup
    function findResourceItem(name, kindHint) {
      const raw = String(name || '').trim();
      if (!raw) return null;
      const up = raw.toUpperCase();
      const noPrefix = raw.replace(/^n:/i, '').toUpperCase();
      const stripped = stripResPrefix(raw).toUpperCase();
      const hint = String(kindHint || '').toUpperCase();

      const hintBonus = (it) => {
        if (!hint) return 0;
        const t = String(it.type || '').toUpperCase();
        const b = String(it.badge || '').toUpperCase();
        if ((hint.includes('DB2') || hint.includes('SQL') || hint.includes('TABLE')) && t === 'DB2') return 2;
        if (hint.includes('IMS') && t === 'IMS') return 2;
        if (hint.includes('CICS') && (t === 'CICS' || b.includes('CICS'))) return 2;
        if ((hint.includes('VSAM') || hint.includes('DATA') || hint.includes('FILE') || hint.includes('DSN')) && (t === 'VSAM' || t === 'CICS')) return 1;
        return 0;
      };

      let best = null;
      let bestScore = -1;
      for (const it of resItems) {
        if (!it) continue;
        const itName = String(it.name || '').toUpperCase();
        const itId = String(it.id || '').toUpperCase();
        const itIdNoN = itId.replace(/^N:/, '');
        const itIdStripped = stripResPrefix(itId).toUpperCase();
        const cicsFiles = Array.isArray(it.dataset?.cics_files)
          ? it.dataset.cics_files.map((x) => String(x).toUpperCase())
          : [];
        let score = -1;
        if (itId && itId !== 'N:' && (itId === up || itIdNoN === noPrefix)) score = 100;
        else if (itName && itName === up) score = 95;
        else if (stripped && itName && itName === stripped) score = 90;
        else if (stripped && itIdStripped && itIdStripped === stripped) score = 85;
        else if (cicsFiles.includes(up) || (stripped && cicsFiles.includes(stripped))) score = 82;
        else if (stripped && itName && (itName.endsWith('.' + stripped) || up.endsWith('.' + itName))) score = 70;
        if (score >= 0) {
          const total = score + hintBonus(it);
          if (total > bestScore) {
            bestScore = total;
            best = it;
          }
        }
      }
      return best;
    }

    // Reverse callers & includers
    const callersMap = new Map();
    const includersMap = new Map();

    const recordRel = (targetMap, targetPath, srcPath, via, lines) => {
      if (!targetPath || !srcPath || targetPath === srcPath) return;
      if (!targetMap.has(targetPath)) targetMap.set(targetPath, new Map());
      const bySrc = targetMap.get(targetPath);
      const existing = bySrc.get(srcPath);
      const f = fileByPath.get(srcPath);
      const normVia = String(via || '').trim().toUpperCase();
      if (existing) {
        if (normVia && (!existing.via || existing.via === 'CALL' || existing.via === 'INCLUDE' || existing.via === 'IMPORT')) {
          existing.via = normVia;
        }
        existing.lines = mergeLines(existing.lines, lines);
      } else {
        bySrc.set(srcPath, {
          path: srcPath,
          name: f?.name || baseName(srcPath),
          lang: langOfFile(f),
          via: normVia || (targetMap === callersMap ? 'CALL' : 'COPY'),
          lines: mergeLines([], lines),
          ref: 'f:' + srcPath,
        });
      }
    };

    for (const l of links) {
      if (!l || !l.a || !l.b || l.a === l.b) continue;
      if (!l.a.startsWith('f:') || !l.b.startsWith('f:')) continue;
      const srcPath = l.a.slice(2);
      const dstPath = l.b.slice(2);
      const lk = String(l.k || '').toLowerCase();
      const srcFile = fileByPath.get(srcPath);
      const dstFile = fileByPath.get(dstPath);
      const labelHint = Array.isArray(l.labels) && l.labels.length ? String(l.labels[0]) : '';
      if (CALL_LINK_KINDS.has(lk)) {
        const defaultVia = (srcFile && entityKindOfFile(srcFile) === 'jcl' && lk === 'call')
          ? 'JCL EXEC'
          : lk.toUpperCase();
        recordRel(callersMap, dstPath, srcPath, labelHint || defaultVia, []);
      } else if (INCLUDE_LINK_KINDS.has(lk)) {
        const isProc = dstFile && (dstFile.kind === 'proc' || /\.proc$/i.test(dstPath));
        const isCopy = dstFile && entityKindOfFile(dstFile) === 'copybook';
        const defaultVia = isProc ? 'EXEC PROC' : (isCopy ? 'COPY' : lk.toUpperCase());
        recordRel(includersMap, dstPath, srcPath, labelHint || defaultVia, []);
        if (isProc && lk === 'import') {
          recordRel(callersMap, dstPath, srcPath, labelHint || 'EXEC PROC', []);
        }
      }
    }

    for (const [srcPathRaw, facts] of Object.entries(codeMap)) {
      if (!facts || typeof facts !== 'object') continue;
      const srcPath = normPath(srcPathRaw);
      if (!srcPath) continue;
      const srcFile = fileByPath.get(srcPath);
      for (const c of facts.calls || []) {
        const name = Array.isArray(c) ? c[0] : (c?.name || c?.target || '');
        const lines = Array.isArray(c) ? c[1] : (c?.lines || []);
        const rawTarget = Array.isArray(c) ? c[2] : (c?.target || '');
        const rawVia = Array.isArray(c) ? c[3] : (c?.via || '');
        const dstPath = resolveFileTarget(rawTarget, name, 'program');
        if (!dstPath || dstPath === srcPath) continue;
        const defaultVia = (srcFile && entityKindOfFile(srcFile) === 'jcl') ? 'JCL EXEC' : 'CALL';
        recordRel(callersMap, dstPath, srcPath, rawVia || defaultVia, lines);
      }
      for (const c of facts.copies || []) {
        const name = Array.isArray(c) ? c[0] : (c?.name || c?.target || '');
        const lines = Array.isArray(c) ? c[1] : (c?.lines || []);
        const rawTarget = Array.isArray(c) ? c[2] : (c?.target || '');
        const rawVia = Array.isArray(c) ? c[3] : (c?.via || '');
        const dstPath = resolveFileTarget(rawTarget, name, 'copybook');
        if (!dstPath || dstPath === srcPath) continue;
        const srcLang = langOfFile(srcFile);
        const defaultVia = srcLang === 'PL/I' ? '%INCLUDE' : srcLang === 'ASM' ? 'MACRO' : srcLang === 'JCL' ? 'EXEC PROC' : 'COPY';
        recordRel(includersMap, dstPath, srcPath, rawVia || defaultVia, lines);
      }
    }

    const sortRels = (m) => [...m.values()].sort((a, b) => a.name.localeCompare(b.name) || a.path.localeCompare(b.path));
    const callersListByPath = new Map();
    for (const [k, m] of callersMap) callersListByPath.set(k, sortRels(m));
    const includersListByPath = new Map();
    for (const [k, m] of includersMap) includersListByPath.set(k, sortRels(m));

    // Entities catalog
    const entitiesById = new Map();
    const aliasToId = new Map();
    const registerEntity = (ent, aliases = []) => {
      if (!ent || !ent.id) return ent;
      if (!entitiesById.has(ent.id)) {
        entitiesById.set(ent.id, ent);
      }
      const addAlias = (k) => {
        if (!k) return;
        const low = String(k).trim().toLowerCase();
        if (low && !aliasToId.has(low)) aliasToId.set(low, ent.id);
      };
      addAlias(ent.id);
      addAlias(ent.label);
      for (const a of aliases) addAlias(a);
      return entitiesById.get(ent.id);
    };

    for (const f of files) {
      if (!f || !f.p) continue;
      const eid = 'f:' + f.p;
      const label = f.name || baseName(f.p);
      registerEntity({
        id: eid,
        label,
        sub: f.p,
        kind: entityKindOfFile(f),
        lang: langOfFile(f),
        path: f.p,
        resourceItem: null,
        flowId: '',
        domainId: domainOfPath(f.p)?.id || '',
      }, [f.p, baseName(f.p), stemOf(f.p)]);
    }

    for (const n of domainNodes) {
      const eid = 'n:' + n.id;
      registerEntity({
        id: eid,
        label: n.label || n.id,
        sub: n.summary || n.d || 'Business domain',
        kind: 'domain',
        lang: 'DOMAIN',
        path: '',
        resourceItem: null,
        flowId: '',
        domainId: n.id,
      }, [n.id]);
    }

    const resEntityIdByKey = new Map();
    for (const it of resItems) {
      const eid = cleanResourceEntityId(it);
      if (!eid) continue;
      const aliases = [it.name, stripResPrefix(eid)];
      if (it.id && it.id !== 'n:') aliases.push(it.id, it.id.replace(/^n:/, ''));
      if (it.devres?.kind === 'db2_table') aliases.push('n:ext.db2.' + it.name, 'ext.db2.' + it.name);
      if (it.devres?.kind === 'ims_segment') aliases.push('n:ext.ims.' + it.name, 'ext.ims.' + it.name);
      const ent = registerEntity({
        id: eid,
        label: it.name,
        sub: it.badge || it.type || 'Resource',
        kind: 'resource',
        lang: it.type || 'DATA',
        path: '',
        resourceItem: it,
        flowId: '',
        domainId: '',
      }, aliases);
      resEntityIdByKey.set(String(it.name || '').toUpperCase(), ent.id);
      if (it.id && it.id !== 'n:') resEntityIdByKey.set(it.id.toUpperCase(), ent.id);
      if (it.devres?.kind === 'db2_table') resEntityIdByKey.set(('n:ext.db2.' + it.name).toUpperCase(), ent.id);
      if (it.devres?.kind === 'ims_segment') resEntityIdByKey.set(('n:ext.ims.' + it.name).toUpperCase(), ent.id);
    }

    for (const r of routes) {
      if (!r || (!r.p && !r.f)) continue;
      const code = String(r.p || baseName(r.f));
      const eid = 'tran:' + code;
      const sc = screens.find((s) => s && s.file && s.file === r.f) || null;
      const candidateFlowId = sc?.journey || ('tran.' + code);
      registerEntity({
        id: eid,
        label: code,
        sub: String(r.d || sc?.name || r.f || 'Transaction'),
        kind: 'transaction',
        lang: String(r.m || 'CICS').toUpperCase(),
        path: r.f || '',
        resourceItem: null,
        flowId: flowById.has(candidateFlowId) ? candidateFlowId : '',
        domainId: r.f ? (domainOfPath(r.f)?.id || '') : '',
        route: r,
        screen: sc,
      }, ['tran.' + code, code]);
    }

    for (const fl of batchFlows) {
      if (!fl || !fl.id) continue;
      const jobName = String(fl.id).replace(/^(all\.)?(job|chain)\./, '');
      const aboutPath = normPath(fl.about || (fl.steps?.[0]?.ref?.startsWith('f:') ? fl.steps[0].ref.slice(2) : ''));
      const eid = 'flow:' + fl.id;
      registerEntity({
        id: eid,
        label: jobName,
        sub: String(fl.title || fl.description || 'Batch job'),
        kind: 'batch',
        lang: fl.id.startsWith('chain.') ? 'CHAIN' : 'BATCH',
        path: aboutPath,
        resourceItem: null,
        flowId: fl.id,
        domainId: aboutPath ? (domainOfPath(aboutPath)?.id || '') : '',
        flow: fl,
      }, [fl.id, jobName]);
    }

    // Helper to resolve or synthesize a resource entity id from a node id or store name
    function ensureResourceEntity(rawIdOrName, kindHint) {
      if (!rawIdOrName) return '';
      const raw = String(rawIdOrName).trim();
      const hit = resEntityIdByKey.get(raw.toUpperCase());
      if (hit) return hit;
      const item = findResourceItem(raw, kindHint);
      if (item) {
        const eid = cleanResourceEntityId(item);
        if (eid && entitiesById.has(eid)) return eid;
      }
      const cleanName = stripResPrefix(raw);
      if (!cleanName) return '';
      const eid = raw.startsWith('n:') ? raw : ('res:' + cleanName);
      if (!entitiesById.has(eid)) {
        registerEntity({
          id: eid,
          label: cleanName,
          sub: String(kindHint || 'Data store'),
          kind: 'resource',
          lang: String(kindHint || 'DATA').toUpperCase(),
          path: '',
          resourceItem: item || null,
          flowId: '',
          domainId: '',
        }, [cleanName, raw]);
      }
      resEntityIdByKey.set(raw.toUpperCase(), eid);
      resEntityIdByKey.set(cleanName.toUpperCase(), eid);
      return eid;
    }

    // Unified directed operational graph (outAdj / inAdj)
    const outAdj = new Map();
    const inAdj = new Map();
    const edgeSeen = new Set();

    const addEdge = (fromId, toId, kind, label) => {
      if (!fromId || !toId || fromId === toId) return;
      if (!entitiesById.has(fromId) || !entitiesById.has(toId)) return;
      const normKind = String(kind || 'link').toLowerCase();
      const normLabel = String(label || normKind).toUpperCase();
      const key = `${fromId}\u0000${toId}\u0000${normKind}`;
      if (edgeSeen.has(key)) return;
      edgeSeen.add(key);
      if (!outAdj.has(fromId)) outAdj.set(fromId, []);
      outAdj.get(fromId).push({ to: toId, kind: normKind, label: normLabel });
      if (!inAdj.has(toId)) inAdj.set(toId, []);
      inAdj.get(toId).push({ from: fromId, kind: normKind, label: normLabel });
    };

    // 1. Edges from reverse-indexed callers & includers
    for (const [dstPath, rels] of callersListByPath) {
      for (const r of rels) {
        addEdge('f:' + r.path, 'f:' + dstPath, 'call', r.via || 'CALL');
      }
    }
    for (const [dstPath, rels] of includersListByPath) {
      for (const r of rels) {
        addEdge('f:' + r.path, 'f:' + dstPath, 'include', r.via || 'COPY');
      }
    }

    // 2. Edges from G.links to external resources / stores
    for (const l of links) {
      if (!l || !l.a || !l.b || l.a === l.b) continue;
      if (!l.a.startsWith('f:')) continue;
      if (l.b.startsWith('n:')) {
        const nodeId = l.b.slice(2);
        const node = nodeById.get(nodeId);
        const isExtStore = nodeId.startsWith('ext.') || nodeId.startsWith('dr.') || Boolean(node?.dataset);
        if (isExtStore || DATA_LINK_KINDS.has(String(l.k || '').toLowerCase())) {
          const resId = ensureResourceEntity(node?.dataset || l.b, l.k);
          const lk = String(l.k || 'data').toLowerCase();
          const lbl = Array.isArray(l.labels) && l.labels[0] ? String(l.labels[0]) : lk;
          addEdge(l.a, resId, lk, lbl);
        }
      }
    }

    // 3. Edges from datasets (readers, writers, layouts)
    for (const d of datasets) {
      if (!d || !d.name) continue;
      const resId = ensureResourceEntity(d.name, d.kind);
      for (const w of d.writers || []) {
        const wp = normPath(w);
        if (wp && fileByPath.has(wp)) addEdge('f:' + wp, resId, 'write', 'WRITES');
      }
      for (const r of d.readers || []) {
        const rp = normPath(r);
        if (rp && fileByPath.has(rp)) addEdge('f:' + rp, resId, 'read', 'READS');
      }
      for (const lay of d.layouts || []) {
        const lp = normPath(lay?.source?.path);
        if (lp && fileByPath.has(lp)) addEdge(resId, 'f:' + lp, 'layout', 'LAYOUT');
      }
    }

    // 4. Edges from codeMap.data
    for (const [srcPathRaw, facts] of Object.entries(codeMap)) {
      const srcPath = normPath(srcPathRaw);
      if (!srcPath || !fileByPath.has(srcPath) || !facts?.data) continue;
      for (const d of facts.data) {
        const name = Array.isArray(d) ? d[0] : (d?.name || '');
        const kind = Array.isArray(d) ? d[1] : (d?.kind || '');
        const access = Array.isArray(d) ? d[2] : (d?.access || '');
        if (!name) continue;
        const item = findResourceItem(name, kind);
        const resId = item ? cleanResourceEntityId(item) : ensureResourceEntity(name, kind);
        const accLow = String(access || '').toLowerCase();
        const edgeKind = /write|insert|update|delete|create|out/.test(accLow) ? 'write' : 'read';
        addEdge('f:' + srcPath, resId, edgeKind, (access || edgeKind).toUpperCase());
      }
    }

    // 5. Edges from transactions & screens
    for (const r of routes) {
      if (!r || (!r.p && !r.f)) continue;
      const code = String(r.p || baseName(r.f));
      const tranId = 'tran:' + code;
      if (r.f && fileByPath.has(r.f)) {
        addEdge(tranId, 'f:' + r.f, 'entry', 'STARTS');
      }
      const sc = screens.find((s) => s && s.file && s.file === r.f);
      if (sc?.behind && r.f && fileByPath.has(r.f)) {
        for (const b of sc.behind) {
          if (!b?.id || b.id === 'f:' + r.f) continue;
          if (b.id.startsWith('f:') && fileByPath.has(b.id.slice(2))) {
            if (b.kind === 'part') addEdge('f:' + r.f, b.id, 'screen', 'SCREEN');
            else addEdge('f:' + r.f, b.id, 'call', 'CALL');
          } else if (b.id.startsWith('n:')) {
            const resId = ensureResourceEntity(b.id, b.kind);
            if (resId) addEdge('f:' + r.f, resId, 'data', 'USES');
          }
        }
      }
    }

    // 6. Edges from batch flows
    const flowStepsByFile = new Map();
    for (const fl of batchFlows) {
      if (!fl || !fl.id) continue;
      const flowEntId = 'flow:' + fl.id;
      const aboutPath = normPath(fl.about || '');
      if (aboutPath && fileByPath.has(aboutPath)) {
        addEdge(flowEntId, 'f:' + aboutPath, 'job', 'RUNS');
      }
      for (const s of fl.steps || []) {
        if (!s?.ref) continue;
        if (s.ref.startsWith('f:')) {
          const sp = s.ref.slice(2);
          if (fileByPath.has(sp)) {
            if (!flowStepsByFile.has(sp)) flowStepsByFile.set(sp, []);
            flowStepsByFile.get(sp).push(fl);
            addEdge(flowEntId, s.ref, 'step', 'EXEC');
            if (aboutPath && aboutPath !== sp && fileByPath.has(aboutPath)) {
              addEdge('f:' + aboutPath, s.ref, 'call', 'JCL EXEC');
            }
          }
        } else if (s.ref.startsWith('n:')) {
          const resId = ensureResourceEntity(s.ref, 'DATA');
          if (resId) addEdge(flowEntId, resId, 'data', 'USES');
        }
      }
    }

    // Precompute domain -> member paths for fast domain operations
    const domainMemberFiles = new Map();
    for (const d of domainNodes) domainMemberFiles.set(d.id, []);
    for (const f of files) {
      if (!f || !f.p) continue;
      const dom = domainOfPath(f.p);
      if (dom) {
        if (!domainMemberFiles.has(dom.id)) domainMemberFiles.set(dom.id, []);
        domainMemberFiles.get(dom.id).push(f);
      }
    }
    for (const list of domainMemberFiles.values()) {
      list.sort((a, b) => (a.name || a.p).localeCompare(b.name || b.p));
    }

    return {
      files,
      nodes,
      links,
      routes,
      screens,
      datasets,
      devres,
      codeMap,
      flowById,
      uniqueFlows,
      batchFlows,
      resItems,
      fileByPath,
      filesByName,
      nodeById,
      nodeParent,
      nodeByDataset,
      domainNodes,
      domainNodeById,
      domainMemberFiles,
      callersListByPath,
      includersListByPath,
      entitiesById,
      entitiesList: [...entitiesById.values()],
      aliasToId,
      outAdj,
      inAdj,
      flowStepsByFile,
      domainOfPath,
      findResourceItem,
      ensureResourceEntity,
    };
  }

  function idx() {
    if (!cache) cache = buildIndex();
    return cache;
  }

  function resolveEntityId(raw) {
    if (!raw) return '';
    const I = idx();
    if (typeof raw === 'object' && raw.id && I.entitiesById.has(raw.id)) return raw.id;
    const s = String(raw).trim();
    if (!s) return '';
    if (I.entitiesById.has(s)) return s;
    if (I.entitiesById.has('f:' + s)) return 'f:' + s;
    if (I.entitiesById.has('n:' + s)) return 'n:' + s;
    if (I.entitiesById.has('res:' + s)) return 'res:' + s;
    if (I.entitiesById.has('tran:' + s)) return 'tran:' + s;
    if (I.entitiesById.has('flow:' + s)) return 'flow:' + s;
    const aliased = I.aliasToId.get(s.toLowerCase());
    if (aliased && I.entitiesById.has(aliased)) return aliased;
    const res = I.findResourceItem(s);
    if (res) {
      const rid = cleanResourceEntityId(res);
      if (rid && I.entitiesById.has(rid)) return rid;
    }
    return '';
  }

  function resolveEntity(raw) {
    const id = resolveEntityId(raw);
    return id ? (idx().entitiesById.get(id) || null) : null;
  }

  // ---------- Public API Methods ----------

  function callersOf(path) {
    const p = normPath(path);
    if (!p) return [];
    return (idx().callersListByPath.get(p) || []).map((r) => ({ ...r, lines: r.lines.slice() }));
  }

  function includersOf(path) {
    const p = normPath(path);
    if (!p) return [];
    return (idx().includersListByPath.get(p) || []).map((r) => ({ ...r, lines: r.lines.slice() }));
  }

  function entryPointsFor(path, maxDepth = 8) {
    const p = normPath(path);
    if (!p) return [];
    const I = idx();
    const limit = Math.max(0, Number.isFinite(Number(maxDepth)) ? Number(maxDepth) : 8);

    // Reverse BFS over callers, includers, and JCL flow step owners
    const visited = new Map();
    visited.set(p, { hops: 0, chain: [p] });
    const queue = [{ path: p, hops: 0, chain: [p] }];

    while (queue.length) {
      const cur = queue.shift();
      if (cur.hops >= limit) continue;
      const parents = [];
      for (const c of I.callersListByPath.get(cur.path) || []) parents.push(c.path);
      for (const inc of I.includersListByPath.get(cur.path) || []) parents.push(inc.path);
      for (const fl of I.flowStepsByFile.get(cur.path) || []) {
        const about = normPath(fl.about || '');
        if (about && about !== cur.path) parents.push(about);
      }
      for (const prevPath of parents) {
        if (!prevPath || visited.has(prevPath)) continue;
        const nextChain = [prevPath, ...cur.chain];
        const rec = { hops: cur.hops + 1, chain: nextChain };
        visited.set(prevPath, rec);
        queue.push({ path: prevPath, hops: rec.hops, chain: nextChain });
      }
    }

    const outByKey = new Map();
    const pushEntry = (entry) => {
      const key = `${entry.kind}:${entry.label.toUpperCase()}`;
      const prev = outByKey.get(key);
      if (!prev || entry.hops < prev.hops) outByKey.set(key, entry);
    };

    // 1. Transactions (routes)
    for (const r of I.routes) {
      if (!r) continue;
      const rf = normPath(r.f);
      if (rf && visited.has(rf)) {
        const info = visited.get(rf);
        const sc = I.screens.find((s) => s && normPath(s.file) === rf) || null;
        const code = String(r.p || baseName(rf));
        const fid = sc?.journey || ('tran.' + code);
        pushEntry({
          kind: 'transaction',
          id: 'tran:' + code,
          label: code,
          desc: String(r.d || sc?.name || ''),
          file: rf,
          hops: info.hops,
          chain: info.chain.slice(),
          route: r,
          screen: sc,
          flow: I.flowById.get(fid) || null,
        });
      }
    }

    // 2. 3270 Screens
    for (const s of I.screens) {
      if (!s) continue;
      let bestInfo = null;
      let matchFile = normPath(s.file);
      if (matchFile && visited.has(matchFile)) {
        bestInfo = visited.get(matchFile);
      }
      for (const b of s.behind || []) {
        if (!b?.id || !b.id.startsWith('f:')) continue;
        const bp = b.id.slice(2);
        if (!visited.has(bp)) continue;
        const cand = visited.get(bp);
        if (!bestInfo || cand.hops < bestInfo.hops) {
          bestInfo = cand;
          if (!matchFile) matchFile = bp;
        }
      }
      if (bestInfo) {
        const label = String(s.name || s.url || baseName(matchFile) || 'Screen');
        const matchedRoute = I.routes.find((r) => normPath(r.f) === normPath(s.file)) || null;
        pushEntry({
          kind: 'screen',
          id: 'screen:' + label,
          label,
          desc: String(s.url || s.description || ''),
          file: normPath(s.file) || matchFile,
          hops: bestInfo.hops,
          chain: bestInfo.chain.slice(),
          route: matchedRoute,
          screen: s,
          flow: (s.journey && I.flowById.get(s.journey)) || null,
        });
      }
    }

    // 3. Batch jobs & chains
    for (const fl of I.batchFlows) {
      if (!fl || !fl.id) continue;
      const about = normPath(fl.about || '');
      let bestHops = Infinity;
      let bestChain = null;
      if (about && visited.has(about)) {
        const info = visited.get(about);
        bestHops = info.hops;
        bestChain = info.chain.slice();
      }
      for (const st of fl.steps || []) {
        if (!st?.ref || !st.ref.startsWith('f:')) continue;
        const sp = st.ref.slice(2);
        if (!visited.has(sp)) continue;
        const info = visited.get(sp);
        const stepHops = (about && about !== sp && !info.chain.includes(about)) ? info.hops + 1 : info.hops;
        if (stepHops < bestHops) {
          bestHops = stepHops;
          bestChain = (about && about !== sp && !info.chain.includes(about))
            ? [about, ...info.chain]
            : info.chain.slice();
        }
      }
      if (bestChain) {
        const label = String(fl.id).replace(/^(all\.)?(job|chain)\./, '');
        const firstFile = about || (fl.steps?.[0]?.ref?.startsWith('f:') ? fl.steps[0].ref.slice(2) : '');
        pushEntry({
          kind: 'batch',
          id: 'flow:' + fl.id,
          label,
          desc: String(fl.title || fl.description || ''),
          file: firstFile,
          hops: bestHops,
          chain: bestChain,
          route: null,
          screen: null,
          flow: fl,
        });
      }
    }

    const kindRank = { transaction: 0, screen: 1, batch: 2 };
    return [...outByKey.values()].sort(
      (a, b) => a.hops - b.hops || (kindRank[a.kind] ?? 9) - (kindRank[b.kind] ?? 9) || a.label.localeCompare(b.label)
    );
  }

  function domainOf(path) {
    return idx().domainOfPath(path);
  }

  function findResourceItem(name, kindHint) {
    return idx().findResourceItem(name, kindHint);
  }

  function domainDossier(domainId) {
    const I = idx();
    const domId = String(domainId || '').replace(/^n:/, '').trim();
    if (!domId) return null;
    const domNode = I.domainNodeById.get(domId) || I.nodeById.get(domId) || null;
    const members = (I.domainMemberFiles.get(domId) || []).slice();
    if (!domNode && !members.length) return null;

    const label = domNode?.label || domId;
    const summary = domNode?.summary || domNode?.d || domNode?.description || '';
    const memberPaths = new Set(members.map((f) => f.p));
    const summedLoc = members.reduce((acc, f) => acc + (Number(f.loc) || 0), 0);
    const loc = summedLoc || (domNode?.stats && typeof domNode.stats.loc === 'number' ? domNode.stats.loc : 0);

    // Entry points entering this domain
    const txMap = new Map();
    for (const r of I.routes) {
      if (!r) continue;
      const rf = normPath(r.f);
      const code = String(r.p || baseName(rf));
      const fl = I.flowById.get('tran.' + code);
      const touches = (rf && memberPaths.has(rf))
        || (fl?.steps || []).some((s) => s?.ref?.startsWith('f:') && memberPaths.has(s.ref.slice(2)));
      if (touches && !txMap.has(code)) {
        txMap.set(code, { code, desc: String(r.d || ''), file: rf, route: r, flowId: fl ? fl.id : '' });
      }
    }
    const scrMap = new Map();
    for (const s of I.screens) {
      if (!s) continue;
      const sf = normPath(s.file);
      const touches = (sf && memberPaths.has(sf))
        || (s.behind || []).some((b) => b?.id?.startsWith('f:') && memberPaths.has(b.id.slice(2)));
      const key = String(s.name || s.url || sf);
      if (touches && key && !scrMap.has(key)) {
        scrMap.set(key, { name: key, url: String(s.url || ''), file: sf, screen: s });
      }
    }
    const batchMap = new Map();
    for (const fl of I.batchFlows) {
      if (!fl || !fl.id) continue;
      const about = normPath(fl.about || '');
      const touches = (about && memberPaths.has(about))
        || (fl.steps || []).some((s) => s?.ref?.startsWith('f:') && memberPaths.has(s.ref.slice(2)));
      if (touches && !batchMap.has(fl.id)) {
        batchMap.set(fl.id, {
          id: fl.id,
          job: String(fl.id).replace(/^(all\.)?(job|chain)\./, ''),
          desc: String(fl.title || fl.description || ''),
          file: about,
          flow: fl,
        });
      }
    }

    // Inbound & outbound cross-domain boundaries
    const inboundMap = new Map();
    const outboundMap = new Map();
    const seenCross = new Set();
    const noteCross = (srcPath, dstPath, kind) => {
      if (!srcPath || !dstPath || srcPath === dstPath) return;
      const srcDom = I.domainOfPath(srcPath);
      const dstDom = I.domainOfPath(dstPath);
      if (!srcDom || !dstDom || srcDom.id === dstDom.id) return;
      const k = String(kind || 'call').toUpperCase();
      const dedup = `${srcPath}\u0000${dstPath}\u0000${k}`;
      if (seenCross.has(dedup)) return;
      seenCross.add(dedup);
      if (dstDom.id === domId) {
        if (!inboundMap.has(srcDom.id)) inboundMap.set(srcDom.id, { id: srcDom.id, label: srcDom.label, count: 0, pairs: [] });
        const bucket = inboundMap.get(srcDom.id);
        bucket.pairs.push({ from: srcPath, to: dstPath, kind: k });
        bucket.count = bucket.pairs.length;
      } else if (srcDom.id === domId) {
        if (!outboundMap.has(dstDom.id)) outboundMap.set(dstDom.id, { id: dstDom.id, label: dstDom.label, count: 0, pairs: [] });
        const bucket = outboundMap.get(dstDom.id);
        bucket.pairs.push({ from: srcPath, to: dstPath, kind: k });
        bucket.count = bucket.pairs.length;
      }
    };

    for (const [dstPath, rels] of I.callersListByPath) {
      for (const r of rels) noteCross(r.path, dstPath, r.via || 'CALL');
    }
    for (const [dstPath, rels] of I.includersListByPath) {
      for (const r of rels) noteCross(r.path, dstPath, r.via || 'COPY');
    }

    const sortDomains = (m) => [...m.values()].sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));

    // Data store ownership (Private vs Shared across domains)
    const stores = new Map();
    const noteStoreAccess = (storeName, kindHint, filePath, mode) => {
      const cleanName = stripResPrefix(storeName);
      if (!cleanName || !filePath) return;
      const item = I.findResourceItem(storeName, kindHint);
      const canonName = item?.name || cleanName;
      const key = canonName.toUpperCase();
      if (!stores.has(key)) {
        stores.set(key, {
          name: canonName,
          item: item || null,
          kind: item?.type || String(kindHint || 'DATA').toUpperCase(),
          readers: new Set(),
          writers: new Set(),
          domains: new Map(),
        });
      }
      const st = stores.get(key);
      if (mode === 'write') st.writers.add(filePath);
      else st.readers.add(filePath);
      const d = I.domainOfPath(filePath);
      if (d) st.domains.set(d.id, d.label);
    };

    for (const d of I.datasets) {
      if (!d || !d.name) continue;
      for (const r of d.readers || []) noteStoreAccess(d.name, d.kind, normPath(r), 'read');
      for (const w of d.writers || []) noteStoreAccess(d.name, d.kind, normPath(w), 'write');
    }
    for (const l of I.links) {
      if (!l || !l.a?.startsWith('f:') || !l.b?.startsWith('n:')) continue;
      const nodeId = l.b.slice(2);
      const node = I.nodeById.get(nodeId);
      if (!nodeId.startsWith('ext.') && !nodeId.startsWith('dr.') && !node?.dataset) continue;
      const lk = String(l.k || '').toLowerCase();
      const mode = /write|update|delete|create/.test(lk) ? 'write' : 'read';
      noteStoreAccess(node?.dataset || l.b, node?.kind || lk, l.a.slice(2), mode);
    }
    for (const [srcPathRaw, facts] of Object.entries(I.codeMap)) {
      const srcPath = normPath(srcPathRaw);
      if (!srcPath || !facts?.data) continue;
      for (const d of facts.data) {
        const name = Array.isArray(d) ? d[0] : (d?.name || '');
        const kind = Array.isArray(d) ? d[1] : (d?.kind || '');
        const access = Array.isArray(d) ? d[2] : (d?.access || '');
        if (!name) continue;
        const mode = /write|insert|update|delete|create|out/i.test(String(access || '')) ? 'write' : 'read';
        noteStoreAccess(name, kind, srcPath, mode);
      }
    }

    const privateStores = [];
    const sharedStores = [];
    for (const st of stores.values()) {
      if (!st.domains.has(domId)) continue;
      const otherDomains = [...st.domains.entries()]
        .filter(([id]) => id !== domId)
        .map(([id, lbl]) => ({ id, label: lbl }))
        .sort((a, b) => a.label.localeCompare(b.label));
      const base = {
        name: st.name,
        item: st.item,
        kind: st.kind,
        readers: [...st.readers].sort(),
        writers: [...st.writers].sort(),
      };
      if (otherDomains.length) {
        sharedStores.push({ ...base, otherDomains });
      } else {
        privateStores.push(base);
      }
    }
    privateStores.sort((a, b) => a.name.localeCompare(b.name));
    sharedStores.sort((a, b) => b.otherDomains.length - a.otherDomains.length || a.name.localeCompare(b.name));

    return {
      id: domId,
      label,
      summary,
      members,
      loc,
      entryPoints: {
        transactions: [...txMap.values()],
        screens: [...scrMap.values()],
        batch: [...batchMap.values()],
      },
      inboundDomains: sortDomains(inboundMap),
      outboundDomains: sortDomains(outboundMap),
      privateStores,
      sharedStores,
    };
  }

  function allEntities() {
    return idx().entitiesList.slice();
  }

  function findShortestPath(fromId, toId, opts = {}) {
    const I = idx();
    const startId = resolveEntityId(fromId);
    const endId = resolveEntityId(toId);
    if (!startId || !endId) {
      return { found: false, hops: [], nodes: [] };
    }
    if (startId === endId) {
      return {
        found: true,
        hops: [],
        nodes: [I.entitiesById.get(startId)],
        undirectedFallback: false,
      };
    }

    const maxDepth = Math.max(1, Math.min(20, Number(opts.maxDepth) || 10));
    const startEnt = I.entitiesById.get(startId);
    const endEnt = I.entitiesById.get(endId);
    const includeDomains = Boolean(opts.includeDomains)
      || startEnt?.kind === 'domain'
      || endEnt?.kind === 'domain';

    const neighborsOf = (curId, allowReverse) => {
      const next = [];
      for (const e of I.outAdj.get(curId) || []) {
        next.push({ to: e.to, kind: e.kind, label: e.label, direction: 'out' });
      }
      if (allowReverse) {
        for (const e of I.inAdj.get(curId) || []) {
          next.push({ to: e.from, kind: e.kind, label: e.label, direction: 'in' });
        }
      }
      if (includeDomains) {
        const curEnt = I.entitiesById.get(curId);
        if (curEnt?.kind === 'domain') {
          for (const f of I.domainMemberFiles.get(curEnt.domainId) || []) {
            next.push({ to: 'f:' + f.p, kind: 'member', label: 'CONTAINS', direction: 'out' });
          }
        } else if (curEnt?.domainId && (endEnt?.kind === 'domain' || allowReverse)) {
          const domEntId = 'n:' + curEnt.domainId;
          if (I.entitiesById.has(domEntId)) {
            next.push({ to: domEntId, kind: 'member', label: 'IN DOMAIN', direction: 'in' });
          }
        }
      }
      return next;
    };

    const runBfs = (allowReverse) => {
      const prev = new Map();
      prev.set(startId, null);
      const queue = [{ id: startId, depth: 0 }];
      while (queue.length) {
        const cur = queue.shift();
        if (cur.depth >= maxDepth) continue;
        for (const edge of neighborsOf(cur.id, allowReverse)) {
          if (prev.has(edge.to)) continue;
          prev.set(edge.to, { from: cur.id, edge });
          if (edge.to === endId) {
            const hops = [];
            const nodeIds = [endId];
            let cursor = endId;
            while (cursor !== startId) {
              const step = prev.get(cursor);
              hops.push({
                from: step.from,
                to: cursor,
                kind: step.edge.kind,
                label: step.edge.label,
                direction: step.edge.direction,
              });
              cursor = step.from;
              nodeIds.push(cursor);
            }
            hops.reverse();
            nodeIds.reverse();
            return {
              found: true,
              hops,
              nodes: nodeIds.map((id) => I.entitiesById.get(id)).filter(Boolean),
              undirectedFallback: allowReverse,
            };
          }
          queue.push({ id: edge.to, depth: cur.depth + 1 });
        }
      }
      return null;
    };

    const directed = runBfs(false);
    if (directed) return directed;
    if (opts.directedOnly) return { found: false, hops: [], nodes: [] };
    const undirected = runBfs(true);
    if (undirected) return undirected;
    return { found: false, hops: [], nodes: [] };
  }

  function neighborhoodOf(entityId, maxHops = 2) {
    const I = idx();
    const centerId = resolveEntityId(entityId);
    const center = centerId ? I.entitiesById.get(centerId) : null;
    if (!center) {
      return { center: null, upstream: [], downstream: [], edges: [] };
    }
    const depthLimit = Math.max(1, Math.min(2, Number(maxHops) || 2));

    const upstreamMap = new Map();
    const downstreamMap = new Map();
    const edges = [];
    const edgeSet = new Set();
    const pushEdge = (from, to, kind, label) => {
      const key = `${from}\u0000${to}\u0000${kind}`;
      if (edgeSet.has(key)) return;
      edgeSet.add(key);
      edges.push({ from, to, kind, label });
    };

    if (center.kind === 'domain') {
      const dossier = domainDossier(center.domainId);
      if (dossier) {
        for (const inDom of dossier.inboundDomains) {
          const eid = 'n:' + inDom.id;
          const ent = I.entitiesById.get(eid);
          if (ent) {
            upstreamMap.set(eid, { entity: ent, hop: 1, kind: 'call', label: `${inDom.count} links` });
            pushEdge(eid, center.id, 'call', `${inDom.count} links`);
          }
        }
        for (const tx of dossier.entryPoints.transactions.slice(0, 8)) {
          const eid = resolveEntityId('tran:' + tx.code);
          const ent = eid ? I.entitiesById.get(eid) : null;
          if (ent) {
            upstreamMap.set(eid, { entity: ent, hop: 1, kind: 'entry', label: 'ENTRY' });
            pushEdge(eid, center.id, 'entry', 'ENTRY');
          }
        }
        for (const b of dossier.entryPoints.batch.slice(0, 8)) {
          const eid = resolveEntityId('flow:' + b.id);
          const ent = eid ? I.entitiesById.get(eid) : null;
          if (ent) {
            upstreamMap.set(eid, { entity: ent, hop: 1, kind: 'batch', label: 'BATCH' });
            pushEdge(eid, center.id, 'batch', 'BATCH');
          }
        }
        for (const outDom of dossier.outboundDomains) {
          const eid = 'n:' + outDom.id;
          const ent = I.entitiesById.get(eid);
          if (ent) {
            downstreamMap.set(eid, { entity: ent, hop: 1, kind: 'call', label: `${outDom.count} links` });
            pushEdge(center.id, eid, 'call', `${outDom.count} links`);
          }
        }
        for (const st of [...dossier.sharedStores, ...dossier.privateStores].slice(0, 12)) {
          const eid = resolveEntityId(st.item ? cleanResourceEntityId(st.item) : st.name);
          const ent = eid ? I.entitiesById.get(eid) : null;
          if (ent && !downstreamMap.has(eid)) {
            const lbl = st.otherDomains ? 'SHARED' : 'PRIVATE';
            downstreamMap.set(eid, { entity: ent, hop: 1, kind: 'data', label: lbl });
            pushEdge(center.id, eid, 'data', lbl);
          }
        }
        if (downstreamMap.size === 0) {
          for (const m of dossier.members.slice(0, 10)) {
            const eid = 'f:' + m.p;
            const ent = I.entitiesById.get(eid);
            if (ent) {
              downstreamMap.set(eid, { entity: ent, hop: 1, kind: 'member', label: 'MEMBER' });
              pushEdge(center.id, eid, 'member', 'MEMBER');
            }
          }
        }
      }
      return {
        center,
        upstream: [...upstreamMap.values()],
        downstream: [...downstreamMap.values()],
        edges,
      };
    }

    // Upstream BFS (incoming edges)
    const upQueue = [{ id: center.id, hop: 0 }];
    while (upQueue.length) {
      const cur = upQueue.shift();
      if (cur.hop >= depthLimit) continue;
      for (const e of I.inAdj.get(cur.id) || []) {
        if (e.from === center.id) continue;
        const ent = I.entitiesById.get(e.from);
        if (!ent) continue;
        pushEdge(e.from, cur.id, e.kind, e.label);
        if (!upstreamMap.has(e.from)) {
          upstreamMap.set(e.from, { entity: ent, hop: cur.hop + 1, kind: e.kind, label: e.label });
          upQueue.push({ id: e.from, hop: cur.hop + 1 });
        }
      }
    }

    // Downstream BFS (outgoing edges)
    const downQueue = [{ id: center.id, hop: 0 }];
    while (downQueue.length) {
      const cur = downQueue.shift();
      if (cur.hop >= depthLimit) continue;
      for (const e of I.outAdj.get(cur.id) || []) {
        if (e.to === center.id) continue;
        const ent = I.entitiesById.get(e.to);
        if (!ent) continue;
        pushEdge(cur.id, e.to, e.kind, e.label);
        if (!downstreamMap.has(e.to)) {
          downstreamMap.set(e.to, { entity: ent, hop: cur.hop + 1, kind: e.kind, label: e.label });
          downQueue.push({ id: e.to, hop: cur.hop + 1 });
        }
      }
    }

    // Keep each neighbor on one side if mutual edges exist (smaller hop wins; downstream wins tie)
    for (const [eid, upRec] of [...upstreamMap.entries()]) {
      const downRec = downstreamMap.get(eid);
      if (downRec) {
        if (upRec.hop < downRec.hop) downstreamMap.delete(eid);
        else upstreamMap.delete(eid);
      }
    }

    const sortSide = (m) => [...m.values()].sort(
      (a, b) => a.hop - b.hop || a.entity.label.localeCompare(b.entity.label)
    );

    return {
      center,
      upstream: sortSide(upstreamMap),
      downstream: sortSide(downstreamMap),
      edges,
    };
  }

  function renderNeighborhoodSvg(neighborhood, opts = {}) {
    if (!neighborhood || !neighborhood.center) return '';
    const compact = Boolean(opts.compact);
    const maxPerCol = Math.max(2, Number(opts.maxPerCol) || (compact ? 6 : 12));
    const idPrefix = String(opts.idPrefix || 'zl-nb').replace(/[^a-zA-Z0-9_-]/g, '');

    const up2 = (neighborhood.upstream || []).filter((x) => x.hop === 2);
    const up1 = (neighborhood.upstream || []).filter((x) => x.hop === 1);
    const down1 = (neighborhood.downstream || []).filter((x) => x.hop === 1);
    const down2 = (neighborhood.downstream || []).filter((x) => x.hop === 2);

    const cols = [];
    if (up2.length) cols.push({ key: 'up2', title: '2 HOPS UP', items: up2 });
    if (up1.length) cols.push({ key: 'up1', title: '1 HOP UP', items: up1 });
    cols.push({ key: 'center', title: 'FOCUS', items: [{ entity: neighborhood.center, hop: 0, kind: 'center', label: '' }] });
    if (down1.length) cols.push({ key: 'down1', title: '1 HOP DOWN', items: down1 });
    if (down2.length) cols.push({ key: 'down2', title: '2 HOPS DOWN', items: down2 });

    const nodeW = compact ? 152 : 172;
    const nodeH = compact ? 42 : 46;
    const colGap = compact ? 64 : 84;
    const rowGap = compact ? 12 : 14;
    const padX = 28;
    const headerH = 28;
    const padBottom = 22;

    // Prepare capped column items
    const preparedCols = cols.map((col) => {
      const cap = col.key === 'center' ? 1 : maxPerCol;
      const shown = col.items.slice(0, cap);
      const overflow = Math.max(0, col.items.length - shown.length);
      return { ...col, shown, overflow, totalRows: shown.length + (overflow > 0 ? 1 : 0) };
    });

    const maxRows = Math.max(1, ...preparedCols.map((c) => c.totalRows));
    const innerH = maxRows * nodeH + Math.max(0, maxRows - 1) * rowGap;
    const svgW = padX * 2 + preparedCols.length * nodeW + Math.max(0, preparedCols.length - 1) * colGap;
    let svgH = headerH + innerH + padBottom;

    // Assign coordinates (vertically centered per column)
    const posById = new Map();
    const renderedNodes = [];
    const overflowPills = [];
    const colBounds = [];

    preparedCols.forEach((col, ci) => {
      const colX = padX + ci * (nodeW + colGap);
      const colH = col.totalRows * nodeH + Math.max(0, col.totalRows - 1) * rowGap;
      const startY = headerH + Math.round((innerH - colH) / 2);
      colBounds.push({
        x: colX,
        cx: colX + nodeW / 2,
        topY: startY,
        bottomY: startY + colH,
        key: col.key,
      });

      col.shown.forEach((rec, ri) => {
        const y = startY + ri * (nodeH + rowGap);
        const ent = rec.entity;
        const box = {
          id: ent.id,
          entity: ent,
          isCenter: col.key === 'center',
          colIdx: ci,
          rowIdx: ri,
          x: colX,
          y,
          w: nodeW,
          h: nodeH,
          cx: colX + nodeW / 2,
          cy: y + nodeH / 2,
          relLabel: rec.label || '',
        };
        posById.set(ent.id, box);
        renderedNodes.push(box);
      });

      if (col.overflow > 0) {
        const y = startY + col.shown.length * (nodeH + rowGap);
        overflowPills.push({
          x: colX,
          y: y + Math.round((nodeH - 28) / 2),
          w: nodeW,
          h: 28,
          count: col.overflow,
        });
      }
    });

    // Color palette & matching userSpaceOnUse markers so arrowheads align seamlessly with lines
    const edgeColorKey = (kind) => (
      kind === 'write'
        ? 'write'
        : (kind === 'read' || kind === 'data')
          ? 'data'
          : kind === 'include'
            ? 'include'
            : 'call'
    );
    const EDGE_COLORS = {
      call: '#babbf1',
      data: '#a6d189',
      write: '#ef9f76',
      include: '#99d1db',
    };
    const markerDefs = Object.entries(EDGE_COLORS).map(([k, color]) => (
      `<marker id="${escAttr(`${idPrefix}-arrow-${k}`)}" viewBox="0 0 10 10" refX="6" refY="5" markerWidth="8" markerHeight="8" markerUnits="userSpaceOnUse" orient="auto">`
      + `<path d="M 0 1.5 L 9.5 5 L 0 8.5 L 2.2 5 z" fill="${color}"/>`
      + `</marker>`
    )).join('');

    // Filter visible edges & assign distributed port offsets along box borders
    const visibleEdges = [];
    for (const e of neighborhood.edges || []) {
      const a = posById.get(e.from);
      const b = posById.get(e.to);
      if (!a || !b || a.id === b.id) continue;
      visibleEdges.push({ e, a, b });
    }

    const outGroups = new Map();
    const inGroups = new Map();
    const addPort = (map, key, item) => {
      if (!map.has(key)) map.set(key, []);
      map.get(key).push(item);
    };

    visibleEdges.forEach((rec, idxEdge) => {
      if (rec.a.colIdx === rec.b.colIdx) return;
      const ltr = rec.a.colIdx < rec.b.colIdx;
      addPort(outGroups, `${rec.a.id}:${ltr ? 'R' : 'L'}`, { idxEdge, otherY: rec.b.cy, otherCol: rec.b.colIdx });
      addPort(inGroups, `${rec.b.id}:${ltr ? 'L' : 'R'}`, { idxEdge, otherY: rec.a.cy, otherCol: rec.a.colIdx });
    });

    const assignPortY = (groups) => {
      const yByIdx = new Map();
      for (const [key, list] of groups.entries()) {
        const nodeId = key.slice(0, key.lastIndexOf(':'));
        const box = posById.get(nodeId);
        if (!box) continue;
        list.sort((u, v) => u.otherY - v.otherY || u.otherCol - v.otherCol || u.idxEdge - v.idxEdge);
        const n = list.length;
        if (n === 1) {
          yByIdx.set(list[0].idxEdge, box.cy);
          continue;
        }
        const usable = Math.min(box.h - 14, Math.max(12, (n - 1) * 6.5));
        const top = box.cy - usable / 2;
        list.forEach((item, i) => {
          yByIdx.set(item.idxEdge, +(top + (usable * i) / (n - 1)).toFixed(2));
        });
      }
      return yByIdx;
    };

    const startYMap = assignPortY(outGroups);
    const endYMap = assignPortY(inGroups);

    // Track skip-column routing lanes so edges never cut through intermediate boxes
    let skipAboveCount = 0;
    let skipBelowCount = 0;
    let maxEdgeY = svgH - padBottom;
    const fmt = (n) => Number(n.toFixed(2));

    const edgePaths = [];
    visibleEdges.forEach(({ e, a, b }, idxEdge) => {
      const colorKey = edgeColorKey(e.kind);
      const stroke = EDGE_COLORS[colorKey];
      const markerUrl = `url(#${escAttr(`${idPrefix}-arrow-${colorKey}`)})`;
      const isDirect = a.isCenter || b.isCenter;
      const tipOffset = 3;
      const stub = 10;
      let d = '';

      if (a.colIdx === b.colIdx) {
        // Same-column edge: straight vertical connector when adjacent, outer gutter arc otherwise
        const rowDiff = b.rowIdx - a.rowIdx;
        if (Math.abs(rowDiff) === 1) {
          const goingDown = rowDiff > 0;
          const x = fmt(a.cx);
          const y1 = fmt(goingDown ? a.y + a.h : a.y);
          const y2 = fmt(goingDown ? b.y - tipOffset : b.y + b.h + tipOffset);
          d = `M ${x} ${y1} L ${x} ${y2}`;
        } else {
          const useLeft = a.colIdx <= Math.floor(preparedCols.length / 2);
          const xStart = fmt(useLeft ? a.x : a.x + a.w);
          const xEnd = fmt(useLeft ? b.x - tipOffset : b.x + b.w + tipOffset);
          const xOuter = fmt(useLeft ? a.x - 18 : a.x + a.w + 18);
          const xStub = fmt(useLeft ? xEnd - 6 : xEnd + 6);
          d = `M ${xStart} ${fmt(a.cy)} C ${xOuter} ${fmt(a.cy)}, ${xOuter} ${fmt(b.cy)}, ${xStub} ${fmt(b.cy)} L ${xEnd} ${fmt(b.cy)}`;
        }
      } else {
        const ltr = a.colIdx < b.colIdx;
        const x1 = fmt(ltr ? a.x + a.w : a.x);
        const y1 = fmt(startYMap.get(idxEdge) ?? a.cy);
        const x2 = fmt(ltr ? b.x - tipOffset : b.x + b.w + tipOffset);
        const y2 = fmt(endYMap.get(idxEdge) ?? b.cy);
        const xLeadOut = fmt(ltr ? x1 + 6 : x1 - 6);
        const xLeadIn = fmt(ltr ? x2 - stub : x2 + stub);
        const colSpan = Math.abs(b.colIdx - a.colIdx);

        if (colSpan > 1) {
          // Route cleanly around the full width of intermediate column boxes (never clipping corners)
          const loCol = Math.min(a.colIdx, b.colIdx) + 1;
          const hiCol = Math.max(a.colIdx, b.colIdx) - 1;
          let midTop = Infinity;
          let midBottom = -Infinity;
          let midLeft = Infinity;
          let midRight = -Infinity;
          for (let c = loCol; c <= hiCol; c++) {
            midTop = Math.min(midTop, colBounds[c].topY);
            midBottom = Math.max(midBottom, colBounds[c].bottomY);
            midLeft = Math.min(midLeft, colBounds[c].x);
            midRight = Math.max(midRight, colBounds[c].x + nodeW);
          }
          const avgY = (y1 + y2) / 2;
          const midCenter = (midTop + midBottom) / 2;
          const goAbove = avgY < midCenter && (midTop - 16 - skipAboveCount * 10) >= headerH + 6;
          let laneY;
          if (goAbove) {
            laneY = midTop - 16 - skipAboveCount * 10;
            skipAboveCount += 1;
          } else {
            laneY = midBottom + 18 + skipBelowCount * 10;
            skipBelowCount += 1;
            if (laneY + 12 > maxEdgeY) maxEdgeY = laneY + 12;
          }
          const shelfStart = fmt(ltr ? Math.max(xLeadOut + 12, midLeft - 4) : Math.min(xLeadOut - 12, midRight + 4));
          const shelfEnd = fmt(ltr ? Math.min(xLeadIn - 12, midRight + 4) : Math.max(xLeadIn + 12, midLeft - 4));
          const dxIn = Math.max(16, Math.abs(shelfStart - xLeadOut) * 0.55);
          const dxOut = Math.max(16, Math.abs(xLeadIn - shelfEnd) * 0.55);
          const c1x = fmt(ltr ? xLeadOut + dxIn : xLeadOut - dxIn);
          const c2x = fmt(ltr ? shelfStart - dxIn : shelfStart + dxIn);
          const c3x = fmt(ltr ? shelfEnd + dxOut : shelfEnd - dxOut);
          const c4x = fmt(ltr ? xLeadIn - dxOut : xLeadIn + dxOut);
          const ly = fmt(laneY);
          d = `M ${x1} ${y1} L ${xLeadOut} ${y1} C ${c1x} ${y1}, ${c2x} ${ly}, ${shelfStart} ${ly} L ${shelfEnd} ${ly} C ${c3x} ${ly}, ${c4x} ${y2}, ${xLeadIn} ${y2} L ${x2} ${y2}`;
        } else {
          const dx = fmt(Math.max(18, Math.abs(xLeadIn - xLeadOut) * 0.5));
          const cx1 = fmt(ltr ? xLeadOut + dx : xLeadOut - dx);
          const cx2 = fmt(ltr ? xLeadIn - dx : xLeadIn + dx);
          d = `M ${x1} ${y1} L ${xLeadOut} ${y1} C ${cx1} ${y1}, ${cx2} ${y2}, ${xLeadIn} ${y2} L ${x2} ${y2}`;
        }
      }

      edgePaths.push(
        `<path class="zl-nb-edge${isDirect ? ' is-direct' : ''}" d="${d}" stroke="${stroke}" marker-end="${markerUrl}"><title>${escHtml(`${a.entity.label} —${e.label}→ ${b.entity.label}`)}</title></path>`
      );
    });

    if (maxEdgeY + padBottom > svgH) {
      svgH = Math.ceil(maxEdgeY + padBottom);
    }

    const colHeaders = preparedCols.map((col, ci) => {
      const x = padX + ci * (nodeW + colGap) + nodeW / 2;
      return `<text class="zl-nb-col-hdr${col.key === 'center' ? ' is-center' : ''}" x="${x}" y="16" text-anchor="middle">${escHtml(col.title)}</text>`;
    }).join('');

    const nodeGroups = renderedNodes.map((box) => {
      const ent = box.entity;
      const st = KIND_STYLE[ent.kind] || { stroke: '#a5adce', fill: 'rgba(165, 173, 206, 0.14)', tag: 'ITEM' };
      const labelTxt = truncLabel(ent.label, compact ? 15 : 18);
      const subTxt = truncLabel(box.isCenter ? (ent.lang || st.tag) : (box.relLabel || ent.lang || st.tag), compact ? 17 : 20);
      const aria = `${ent.label} (${ent.kind})${box.isCenter ? ' — focused item' : box.relLabel ? ' — ' + box.relLabel : ''}`;
      return `<g class="zl-nb-node${box.isCenter ? ' is-center' : ''}" role="button" tabindex="0" data-nb-id="${escAttr(ent.id)}" data-nb-kind="${escAttr(ent.kind)}" aria-label="${escAttr(aria)}">`
        + `<title>${escHtml(ent.label + (ent.sub ? ' — ' + ent.sub : ''))}</title>`
        + `<rect class="zl-nb-box" x="${box.x}" y="${box.y}" width="${box.w}" height="${box.h}" rx="8" fill="${box.isCenter ? 'rgba(186, 187, 241, 0.22)' : st.fill}" stroke="${st.stroke}" stroke-width="${box.isCenter ? '2' : '1.25'}"/>`
        + `<rect x="${box.x}" y="${box.y + 6}" width="3.5" height="${box.h - 12}" rx="2" fill="${st.stroke}"/>`
        + `<text class="zl-nb-label" x="${box.x + 12}" y="${box.y + (compact ? 18 : 20)}">${escHtml(labelTxt)}</text>`
        + `<text class="zl-nb-sub" x="${box.x + 12}" y="${box.y + (compact ? 33 : 36)}">${escHtml(subTxt)}</text>`
        + `</g>`;
    }).join('');

    const pillsHtml = overflowPills.map((p) => (
      `<g class="zl-nb-more" aria-hidden="true">`
      + `<rect x="${p.x}" y="${p.y}" width="${p.w}" height="${p.h}" rx="14" fill="rgba(65, 69, 89, 0.55)" stroke="rgba(165, 173, 206, 0.35)" stroke-dasharray="3 3"/>`
      + `<text class="zl-nb-more-txt" x="${p.x + p.w / 2}" y="${p.y + 18}" text-anchor="middle">+${p.count} more</text>`
      + `</g>`
    )).join('');

    return `<svg class="zl-nb-svg" viewBox="0 0 ${svgW} ${svgH}" width="${svgW}" height="${svgH}" role="img" aria-label="${escAttr(`Neighborhood diagram for ${neighborhood.center.label}`)}">`
      + `<defs>${markerDefs}</defs>`
      + `<g class="zl-nb-headers">${colHeaders}</g>`
      + `<g class="zl-nb-edges">${edgePaths.join('')}</g>`
      + `<g class="zl-nb-nodes">${nodeGroups}${pillsHtml}</g>`
      + `</svg>`;
  }

  function resetCache() {
    cache = null;
  }

  const REL = {
    callersOf,
    includersOf,
    entryPointsFor,
    domainOf,
    findResourceItem,
    domainDossier,
    allEntities,
    resolveEntityId,
    resolveEntity,
    findShortestPath,
    neighborhoodOf,
    renderNeighborhoodSvg,
    resetCache,
  };

  S.rel = REL;
  window.ZL_REL = REL;
})();
