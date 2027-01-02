// lucille: Stitch shell Batch view (JCL job flows, scheduled chains, and Step-by-Step Pipeline detail).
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

  function isJclFile(path, fileInfo) {
    if (fileInfo) {
      return fileInfo.kind === 'job' || String(fileInfo.l || '').toUpperCase() === 'JCL';
    }
    return /\.(jcl|proc)$/i.test(String(path || ''));
  }

  function tagBadgeClass(tag) {
    if (tag === 'DB2' || tag === 'BMS') return 'blue';
    if (tag === 'IMS') return 'green';
    if (tag === 'MQ') return 'peach';
    return 'muted';
  }

  function roleBadgeClass(role) {
    const r = String(role || '').toUpperCase();
    if (r === 'CREATE' || r === 'CREATES') return 'green';
    if (r === 'WRITE' || r === 'WRITES') return 'peach';
    if (r === 'UPDATE' || r === 'UPDATES') return 'yellow';
    if (r === 'DELETE' || r === 'DELETES') return 'peach';
    if (r === 'READ' || r === 'READS') return 'blue';
    return 'muted';
  }

  function normalizeStoreId(rawId) {
    const raw = String(rawId || '').trim();
    const withoutN = raw.replace(/^n:/, '');
    let kind = 'DATASET';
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

  function buildBatchItems() {
    const fileByPath = new Map(files.map((f) => [f.p, f]));
    const batchFlows = S.getDeduplicatedBatchFlows();
    const items = batchFlows.map((f) => {
      const steps = f.steps || [];
      const jclRef = f.about ? 'f:' + f.about : (steps[0]?.ref || '');
      const jclFile = jclRef.startsWith('f:') ? fileByPath.get(jclRef.slice(2)) : null;

      // Unique programs executed in this flow (non-JCL files in steps)
      const progRefs = new Set();
      for (const s of steps) {
        if (!s.ref || !s.ref.startsWith('f:')) continue;
        const p = s.ref.slice(2);
        const info = fileByPath.get(p);
        if (!isJclFile(p, info)) progRefs.add(p);
      }

      // Derive subsystem/resource tags (DB2, IMS, MQ, CICS, DATA) from flow data & links
      const tagSet = new Set();
      const checkNode = (id) => {
        if (!id) return;
        if (id.includes('ext.db2.')) tagSet.add('DB2');
        else if (id.includes('ext.ims.')) tagSet.add('IMS');
        else if (id.includes('ext.mq.')) tagSet.add('MQ');
        else if (id.includes('ext.cics.')) tagSet.add('CICS');
        else if (id.includes('ext.datasets.')) tagSet.add('DATA');
      };
      for (const d of f.data || []) checkNode(d);
      const sources = new Set([jclRef, ...[...progRefs].map((p) => 'f:' + p)]);
      for (const src of sources) if (src) for (const l of S.linksFrom(src)) checkNode(l.b);

      const tags = [...tagSet];
      const desc = (jclFile && jclFile.d) || f.title || f.description || '';
      return {
        id: f.id,
        job: f.id.replace(/^(all\.)?(job|chain)\./, ''),
        desc,
        tags,
        steps: steps.length,
        programs: progRefs.size,
        kind: f.id.startsWith('chain.') ? 'chain' : 'job',
        file: jclFile?.p || '',
        flow: f,
      };
    });
    return { items, fileByPath };
  }

  function resolveBatchTarget(batchItemOrId) {
    const { items, fileByPath } = buildBatchItems();
    if (!batchItemOrId) return null;

    if (typeof batchItemOrId === 'object') {
      const id = String(batchItemOrId.id || '').trim();
      const byId = id ? items.find((it) => it.id === id) : null;
      if (byId) return { item: byId, flow: byId.flow, fileByPath };
      const flow = (id && flowById.get(id)) || batchItemOrId.flow || (Array.isArray(batchItemOrId.steps) ? batchItemOrId : null);
      const file = batchItemOrId.file || flow?.about || '';
      const jclFile = file ? fileByPath.get(file) : null;
      const jobName = batchItemOrId.job || (id ? id.replace(/^(all\.)?(job|chain)\./, '') : (jclFile?.name || file.split('/').pop().replace(/\.[^.]+$/, '') || 'Batch Job'));
      return {
        item: {
          id: id || flow?.id || ('job.' + jobName),
          job: jobName,
          desc: batchItemOrId.desc || jclFile?.d || flow?.description || flow?.title || '',
          tags: Array.isArray(batchItemOrId.tags) ? batchItemOrId.tags : [],
          steps: Array.isArray(flow?.steps) ? flow.steps.length : (Number(batchItemOrId.steps) || 0),
          programs: Number(batchItemOrId.programs) || 0,
          kind: batchItemOrId.kind || (id.startsWith('chain.') ? 'chain' : 'job'),
          file: file || jclFile?.p || '',
        },
        flow: flow || { id: id || ('job.' + jobName), title: jobName, description: batchItemOrId.desc || '', about: file, steps: [] },
        fileByPath,
      };
    }

    const raw = String(batchItemOrId).trim();
    const clean = raw.replace(/^(?:flow|f):/, '');
    const cleanUp = clean.toUpperCase();

    const exactItem = items.find((it) => (
      it.id === clean
      || it.id === raw
      || it.id === 'all.' + clean
      || it.id.replace(/^all\./, '') === clean.replace(/^all\./, '')
      || it.job.toUpperCase() === cleanUp
      || it.file === clean
    ));
    if (exactItem) return { item: exactItem, flow: exactItem.flow, fileByPath };

    const directFlow = flowById.get(clean) || flowById.get('all.' + clean) || flowById.get('job.' + clean) || flowById.get('chain.' + clean);
    if (directFlow) {
      const fPath = directFlow.about || (directFlow.steps?.[0]?.ref?.startsWith('f:') ? directFlow.steps[0].ref.slice(2) : '');
      const jclFile = fPath ? fileByPath.get(fPath) : null;
      const jobName = directFlow.id.replace(/^(all\.)?(job|chain)\./, '');
      return {
        item: {
          id: directFlow.id,
          job: jobName,
          desc: jclFile?.d || directFlow.description || directFlow.title || '',
          tags: [],
          steps: (directFlow.steps || []).length,
          programs: 0,
          kind: directFlow.id.startsWith('chain.') ? 'chain' : 'job',
          file: jclFile?.p || fPath || '',
        },
        flow: directFlow,
        fileByPath,
      };
    }

    const jclFile = fileByPath.get(clean) || files.find((f) => String(f.name || '').toUpperCase() === cleanUp);
    if (jclFile) {
      const jobName = jclFile.name || jclFile.p.split('/').pop().replace(/\.[^.]+$/, '');
      const calledSteps = S.linksFrom('f:' + jclFile.p)
        .filter((l) => l.b && l.b.startsWith('f:'))
        .map((l) => ({ ref: l.b, note: '' }));
      return {
        item: {
          id: 'job.' + jobName,
          job: jobName,
          desc: jclFile.d || '',
          tags: [],
          steps: calledSteps.length,
          programs: calledSteps.length,
          kind: 'job',
          file: jclFile.p,
        },
        flow: { id: 'job.' + jobName, title: 'Job ' + jobName, description: jclFile.d || '', about: jclFile.p, steps: calledSteps },
        fileByPath,
      };
    }

    return null;
  }

  function parseNoteIo(note, findResource) {
    const text = String(note || '');
    const inputs = [];
    const outputs = [];
    if (!text) return { inputs, outputs };

    const patterns = [
      { re: /\b(?:reads|reading|takes)\s+([^.;]+?)(?=\s+(?:from|and\s+(?:writes|creates|updates|deletes)|writes|creates|updates|deletes)\b|[.;]|$)/gi, role: 'READ', bucket: inputs },
      { re: /\bcreates\s+([^.;]+?)(?=\s+(?:and\s+(?:reads|writes|updates|deletes)|reads|writes|updates|deletes)\b|[.;]|$)/gi, role: 'CREATE', bucket: outputs },
      { re: /\bwrites\s+([^.;]+?)(?=\s+(?:and\s+(?:reads|creates|updates|deletes)|reads|creates|updates|deletes)\b|[.;]|$)/gi, role: 'WRITE', bucket: outputs },
      { re: /\bupdates\s+([^.;]+?)(?=\s+(?:and\s+(?:reads|creates|writes|deletes)|reads|creates|writes|deletes)\b|[.;]|$)/gi, role: 'UPDATE', bucket: outputs },
      { re: /\bdeletes\s+([^.;]+?)(?=\s+(?:and\s+(?:reads|creates|writes|updates)|reads|creates|writes|updates)\b|[.;]|$)/gi, role: 'DELETE', bucket: outputs },
    ];

    for (const { re, role, bucket } of patterns) {
      let m;
      while ((m = re.exec(text)) !== null) {
        const rawList = String(m[1] || '');
        const parts = rawList.split(/\s*,\s*|\s+and\s+/i);
        for (const rawPart of parts) {
          const tok = rawPart
            .replace(/\s*\([^)]*\)\s*/g, '')
            .replace(/^\+\d+\s+more.*$/i, '')
            .replace(/^["'`]+|["'`]+$/g, '')
            .trim();
          if (!tok || tok.length < 2 || /\s/.test(tok)) continue;
          const resItem = findResource(tok);
          if (resItem || /^[A-Z0-9@#$][A-Z0-9@#$._-]*\.[A-Z0-9@#$._-]+$/i.test(tok)) {
            bucket.push({
              name: resItem?.name || tok,
              role,
              kind: resItem?.type || 'VSAM',
              resourceItem: resItem,
            });
          }
        }
      }
    }
    return { inputs, outputs };
  }

  function buildPipelineModel(resolved) {
    const { item, flow, fileByPath } = resolved;
    const findResource = makeResourceFinder();
    const nodeById = new Map((nodes || []).map((n) => [n.id, n]));
    const isChain = item.kind === 'chain' || String(flow?.id || '').startsWith('chain.');
    const jclPath = item.file || flow?.about || '';
    const jclFile = jclPath ? fileByPath.get(jclPath) : null;
    const rawSteps = Array.isArray(flow?.steps) ? flow.steps : [];

    // Skip synthetic job-overview intro step generated by batch.py ("Job X ... Its N steps follow, in order.")
    let introNote = '';
    let workSteps = rawSteps;
    if (
      rawSteps.length > 1
      && !isChain
      && jclPath
      && rawSteps[0]?.ref === 'f:' + jclPath
      && /\bsteps?\s+follow\b/i.test(String(rawSteps[0]?.note || ''))
    ) {
      introNote = String(rawSteps[0].note || '');
      workSteps = rawSteps.slice(1);
    }

    // Index G.crud members if available
    const crudByPath = new Map();
    for (const m of G.crud?.members || []) {
      const p = String(m.ref || '').replace(/^f:/, '');
      if (p) crudByPath.set(p, m);
    }
    const crudStores = G.crud?.stores || [];

    const uniqueProgs = new Set();
    const storeAgg = new Map();
    const recordAggStore = (entry, stepLabel, stepIdx) => {
      const key = String(entry.name || '').trim().toUpperCase();
      if (!key) return;
      let agg = storeAgg.get(key);
      if (!agg) {
        const resItem = entry.resourceItem || findResource(entry.name, entry.kind);
        agg = {
          name: resItem?.name || entry.name,
          kind: resItem?.type || entry.kind || 'DATASET',
          roles: new Set(),
          writerSteps: new Set(),
          readerSteps: new Set(),
          stepLabels: new Set(),
          resourceItem: resItem,
        };
        storeAgg.set(key, agg);
      }
      const role = String(entry.role || 'USE').toUpperCase();
      agg.roles.add(role);
      if (stepLabel) agg.stepLabels.add(stepLabel);
      if (stepIdx >= 0) {
        if (role === 'WRITE' || role === 'CREATE') agg.writerSteps.add(stepIdx);
        if (role === 'READ' || role === 'UPDATE') agg.readerSteps.add(stepIdx);
      }
    };

    const steps = workSteps.map((s, idx) => {
      const refStr = String(s.ref || '');
      const refPath = refStr.startsWith('f:') ? refStr.slice(2) : String(s.path || '');
      const stepFile = refPath ? fileByPath.get(refPath) : null;
      const note = String(s.note || s.desc || '');
      const stepMatch = note.match(/^Step\s+([A-Z0-9@#$_-]+)(?:\s+runs\s+([A-Z0-9@#$_-]+)(\s*\(utility\))?)?/i);
      const isUtility = Boolean(s.utility || (stepMatch && stepMatch[3]));
      const isCallee = /,\s*called\s+by\s+/i.test(note);
      const memberFromFile = stepFile?.name || (refPath ? refPath.split('/').pop().replace(/\.[^.]+$/, '') : '');
      const stepLabel = s.step || s.label || (stepMatch && stepMatch[1]) || (isChain ? memberFromFile : '') || `STEP${String(idx + 1).padStart(2, '0')}`;
      const memberName = s.pgm || s.proc || (stepMatch && stepMatch[2]) || s.name || memberFromFile || stepLabel;
      const desc = note || stepFile?.d || '';

      if (refPath && !isJclFile(refPath, stepFile)) uniqueProgs.add(refPath);

      const inputMap = new Map();
      const outputMap = new Map();
      const addInput = (name, role, kindHint, resItemOverride) => {
        const clean = String(name || '').trim();
        if (!clean) return;
        const resItem = resItemOverride || findResource(clean, kindHint);
        const resolvedName = resItem?.name || clean;
        const k = resolvedName.toUpperCase();
        if (!inputMap.has(k)) {
          inputMap.set(k, {
            name: resolvedName,
            role: role || 'READ',
            kind: resItem?.type || kindHint || 'DATASET',
            resourceItem: resItem,
          });
        }
      };
      const addOutput = (name, role, kindHint, resItemOverride) => {
        const clean = String(name || '').trim();
        if (!clean) return;
        const resItem = resItemOverride || findResource(clean, kindHint);
        const resolvedName = resItem?.name || clean;
        const k = resolvedName.toUpperCase();
        if (!outputMap.has(k)) {
          outputMap.set(k, {
            name: resolvedName,
            role: role || 'WRITE',
            kind: resItem?.type || kindHint || 'DATASET',
            resourceItem: resItem,
          });
        }
      };

      // 1) Explicit I/O arrays on step object (if provided)
      for (const x of s.reads || s.inputs || []) addInput(typeof x === 'string' ? x : x.name, 'READ', x?.kind);
      for (const x of s.creates || []) addOutput(typeof x === 'string' ? x : x.name, 'CREATE', x?.kind);
      for (const x of s.writes || s.outputs || []) addOutput(typeof x === 'string' ? x : x.name, 'WRITE', x?.kind);
      for (const x of s.updates || []) addOutput(typeof x === 'string' ? x : x.name, 'UPDATE', x?.kind);
      for (const x of s.deletes || []) addOutput(typeof x === 'string' ? x : x.name, 'DELETE', x?.kind);

      // 2) Step note I/O extraction (crucial for JCL utility steps sharing jclPath)
      const parsedNote = parseNoteIo(note, findResource);
      for (const x of parsedNote.inputs) addInput(x.name, x.role, x.kind, x.resourceItem);
      for (const x of parsedNote.outputs) addOutput(x.name, x.role, x.kind, x.resourceItem);

      // 3) Program/Job-level metadata from codeMap, datasets, links, and CRUD
      const attachMemberIo = Boolean(refPath && (refPath !== jclPath || isChain || workSteps.length === 1));
      if (attachMemberIo) {
        const cData = codeMap[refPath]?.data || [];
        for (const d of cData) {
          const dName = Array.isArray(d) ? d[0] : (d.name || '');
          const dKind = Array.isArray(d) ? d[1] : (d.kind || '');
          const dAcc = String(Array.isArray(d) ? d[2] : (d.access || '')).toLowerCase();
          if (dAcc.includes('read')) addInput(dName, 'READ', dKind);
          if (dAcc.includes('write') || dAcc.includes('create') || dAcc.includes('update') || dAcc.includes('delete')) {
            const role = dAcc.includes('create') ? 'CREATE' : dAcc.includes('update') ? 'UPDATE' : dAcc.includes('delete') ? 'DELETE' : 'WRITE';
            addOutput(dName, role, dKind);
          }
          if (!dAcc.includes('read') && !dAcc.includes('write') && !dAcc.includes('create') && !dAcc.includes('update') && !dAcc.includes('delete')) {
            addInput(dName, 'USE', dKind);
          }
        }
        for (const ds of datasets || []) {
          if ((ds.readers || []).includes(refPath)) addInput(ds.name, 'READ', ds.kind);
          if ((ds.writers || []).includes(refPath)) addOutput(ds.name, 'WRITE', ds.kind);
        }
        for (const l of S.linksFrom('f:' + refPath)) {
          if (l.k !== 'data' || !l.b || !l.b.startsWith('n:')) continue;
          const node = nodeById.get(l.b.slice(2));
          const norm = normalizeStoreId(l.b);
          const storeName = node?.dataset || node?.label || norm.name;
          const keyUp = (findResource(storeName, norm.kind)?.name || storeName).toUpperCase();
          if (inputMap.has(keyUp) || outputMap.has(keyUp)) continue;
          const hint = String(l.access || l.role || l.d || '').toLowerCase();
          if (/write|create|output|insert|update|delete/.test(hint)) {
            const role = hint.includes('create') ? 'CREATE' : hint.includes('update') ? 'UPDATE' : hint.includes('delete') ? 'DELETE' : 'WRITE';
            addOutput(storeName, role, norm.kind);
          } else {
            addInput(storeName, 'READ', norm.kind);
          }
        }
        const crudMem = crudByPath.get(refPath);
        if (crudMem && crudMem.ops) {
          for (const [storeIdxStr, letters] of Object.entries(crudMem.ops)) {
            const st = crudStores[Number(storeIdxStr)];
            if (!st?.name) continue;
            const lets = String(letters || '').toUpperCase();
            if (lets.includes('R')) addInput(st.name, 'READ', st.kind);
            if (lets.includes('C')) addOutput(st.name, 'CREATE', st.kind);
            if (lets.includes('U')) addOutput(st.name, 'UPDATE', st.kind);
            if (lets.includes('D')) addOutput(st.name, 'DELETE', st.kind);
          }
        }
      }

      const inputs = [...inputMap.values()];
      const outputs = [...outputMap.values()];
      for (const inp of inputs) recordAggStore(inp, stepLabel, idx);
      for (const out of outputs) recordAggStore(out, stepLabel, idx);

      return {
        index: idx + 1,
        stepLabel,
        memberName,
        isUtility,
        isCallee,
        isJcl: isJclFile(refPath, stepFile),
        ref: refStr || (refPath ? 'f:' + refPath : ''),
        path: refPath,
        file: stepFile,
        desc,
        inputs,
        outputs,
      };
    });

    // Include flow-level data & job-level links/datasets in the All Data Stores summary
    for (const dId of flow?.data || []) {
      const node = nodeById.get(String(dId).replace(/^n:/, ''));
      const norm = normalizeStoreId(dId);
      const name = node?.dataset || node?.label || norm.name;
      recordAggStore({ name, role: 'USE', kind: norm.kind }, '', -1);
    }
    if (jclPath) {
      for (const ds of datasets || []) {
        if ((ds.readers || []).includes(jclPath)) recordAggStore({ name: ds.name, role: 'READ', kind: ds.kind }, item.job, -1);
        if ((ds.writers || []).includes(jclPath)) recordAggStore({ name: ds.name, role: 'WRITE', kind: ds.kind }, item.job, -1);
      }
      for (const l of S.linksFrom('f:' + jclPath)) {
        if (l.k !== 'data' || !l.b || !l.b.startsWith('n:')) continue;
        const node = nodeById.get(l.b.slice(2));
        const norm = normalizeStoreId(l.b);
        const name = node?.dataset || node?.label || norm.name;
        const keyUp = (findResource(name, norm.kind)?.name || name).toUpperCase();
        if (!storeAgg.has(keyUp)) {
          recordAggStore({ name, role: 'USE', kind: norm.kind }, item.job, -1);
        }
      }
    }

    const stores = [...storeAgg.values()].map((st) => {
      let handoff = false;
      for (const w of st.writerSteps) {
        for (const r of st.readerSteps) {
          if (r > w) { handoff = true; break; }
        }
        if (handoff) break;
      }
      const roles = [...st.roles];
      if (roles.length > 1 && roles.includes('USE')) {
        roles.splice(roles.indexOf('USE'), 1);
      }
      return {
        name: st.name,
        kind: st.kind,
        roles,
        handoff,
        stepLabels: [...st.stepLabels],
        resourceItem: st.resourceItem,
      };
    });

    // Collect subsystem tags
    const tagSet = new Set(item.tags || []);
    for (const st of stores) {
      const k = String(st.kind || '').toUpperCase();
      if (k === 'DB2' || k === 'IMS' || k === 'MQ' || k === 'CICS') tagSet.add(k);
      else tagSet.add('DATA');
    }

    return {
      item,
      flow,
      isChain,
      jclPath,
      jclFile,
      introNote,
      steps,
      stores,
      uniqueProgramCount: uniqueProgs.size,
      tags: [...tagSet],
    };
  }

  function renderBatchDetail(batchItemOrId, returnFn, backLabel = 'Back to Batch') {
    const main = S.main;
    if (!main) return;

    const resolved = resolveBatchTarget(batchItemOrId);
    const backFn = typeof returnFn === 'function' ? returnFn : renderBatch;
    if (!resolved) {
      main.innerHTML = `
        <div class="zl-page">
          <div class="zl-detail-actions">
            <button type="button" class="zl-back-btn" id="zl-batch-back">← ${h(backLabel)}</button>
          </div>
          <div class="zl-empty">Batch job or chain details were not found in this scan.</div>
        </div>
      `;
      document.getElementById('zl-batch-back')?.addEventListener('click', () => backFn());
      return;
    }

    main.scrollTop = 0;
    const model = buildPipelineModel(resolved);
    const { item, flow, isChain, jclPath, jclFile, introNote, steps, stores, uniqueProgramCount, tags } = model;
    const cvEnabled = hasCodeViewer();
    const selfReturn = () => renderBatchDetail(batchItemOrId, returnFn, backLabel);
    const selfBackLabel = `Back to ${item.job}`;
    const descText = item.desc || introNote || flow?.description || '';
    const impactTarget = jclPath ? 'f:' + jclPath : (flow?.id || '');
    const nbTarget = jclPath ? 'f:' + jclPath : (flow?.id ? 'flow:' + flow.id : '');

    const renderIoBadge = (io, stepIdx, dir, ioIdx) => {
      const tip = io.resourceItem
        ? `Inspect ${io.name} (${io.role})`
        : `View data lineage for ${io.name} (${io.role})`;
      return `<button type="button" class="zl-badge ${roleBadgeClass(io.role)} zl-pipeline-io-btn" data-step-io-step="${stepIdx}" data-step-io-dir="${dir}" data-step-io-idx="${ioIdx}" title="${hk(tip)}" aria-label="${hk(tip)}"><span>${h(io.role)}</span> · <span class="zl-mono">${h(io.name)}</span></button>`;
    };

    const stepsHtml = steps.length
      ? `<div class="zl-pipeline-list" id="zl-batch-pipeline">
          ${steps.map((st, idx) => {
            const langLbl = st.file ? formatLangLabel(st.file.l || st.file.kind) : (st.isUtility ? 'Utility' : '');
            const canInspect = Boolean(st.file);
            const canSource = Boolean(cvEnabled && st.path);
            const canMap = Boolean(st.ref && (SC.exists?.(st.ref) ?? true));
            return `
              <article class="zl-pipeline-step" data-step-idx="${idx}" style="padding:14px 16px;border-radius:10px;border:1px solid var(--hair);background:var(--frappe-mantle);margin-bottom:12px;">
                <div class="zl-pipeline-step-hdr" style="display:flex;align-items:flex-start;justify-content:space-between;gap:12px;flex-wrap:wrap;">
                  <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;min-width:0;">
                    <span class="zl-badge">Step ${st.index}</span>
                    <span class="zl-mono zl-cell-title">${h(st.stepLabel)}</span>
                    ${st.memberName && st.memberName.toUpperCase() !== st.stepLabel.toUpperCase()
                      ? `<span class="zl-badge blue">${h(st.memberName)}</span>`
                      : ''}
                    ${st.isUtility ? '<span class="zl-badge muted">UTILITY</span>' : ''}
                    ${st.isCallee ? '<span class="zl-badge muted">SUBPROGRAM</span>' : ''}
                    ${langLbl && !st.isUtility ? `<span class="zl-badge muted">${h(langLbl)}</span>` : ''}
                  </div>
                  <div class="zl-pipeline-step-acts" style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                    ${canInspect ? `<button type="button" class="zl-copy-btn" data-step-inspect="${idx}" title="Inspect ${hk(st.memberName)}" aria-label="Inspect ${hk(st.memberName)}">Inspect Program</button>` : ''}
                    ${canSource ? `<button type="button" class="zl-copy-btn" data-step-code="${idx}" title="View source of ${hk(st.path)}" aria-label="View source of ${hk(st.memberName)}">View Source</button>` : ''}
                    ${canMap ? `<button type="button" class="zl-copy-btn" data-step-map="${idx}" title="Open ${hk(st.memberName)} on map" aria-label="Open ${hk(st.memberName)} on map">Open on Map</button>` : ''}
                  </div>
                </div>
                ${st.desc ? `<p class="zl-cell-muted" style="margin:8px 0 0;line-height:1.5;">${h(st.desc)}</p>` : ''}
                ${st.path ? `<div class="zl-cell-sub" style="margin-top:4px;">${h(st.path)}</div>` : ''}
                ${(st.inputs.length || st.outputs.length) ? `
                  <div class="zl-pipeline-io" style="display:flex;flex-wrap:wrap;gap:12px;margin-top:10px;padding-top:10px;border-top:1px solid var(--hair);">
                    ${st.inputs.length ? `
                      <div class="zl-pipeline-io-group" style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                        <span class="zl-mono zl-cell-muted" style="font-size:11px;text-transform:uppercase;">Inputs</span>
                        ${st.inputs.map((inp, ioIdx) => renderIoBadge(inp, idx, 'in', ioIdx)).join('')}
                      </div>
                    ` : ''}
                    ${st.outputs.length ? `
                      <div class="zl-pipeline-io-group" style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                        <span class="zl-mono zl-cell-muted" style="font-size:11px;text-transform:uppercase;">Outputs</span>
                        ${st.outputs.map((out, ioIdx) => renderIoBadge(out, idx, 'out', ioIdx)).join('')}
                      </div>
                    ` : ''}
                  </div>
                ` : ''}
              </article>
            `;
          }).join('')}
        </div>`
      : '<div class="zl-empty">No execution steps were recorded for this batch flow.</div>';

    const storesHtml = stores.length
      ? `<div class="zl-table-scroll zl-table-compact">
          <div class="zl-table-hdr">
            <div class="zl-col-4">Data Store</div>
            <div class="zl-col-2">Type</div>
            <div class="zl-col-3">Access &amp; Handoffs</div>
            <div class="zl-col-2">Steps</div>
            <div class="zl-col-1 zl-right">Lineage</div>
          </div>
          <div class="zl-table-body" id="zl-batch-stores-body">
            ${stores.map((st, idx) => `
              <div class="zl-row zl-batch-store-row" tabindex="0" role="button" data-store-idx="${idx}" title="${hk(st.resourceItem ? 'Inspect ' + st.name : 'View lineage for ' + st.name)}">
                <div class="zl-col-4 zl-mono zl-cell-title zl-trunc" title="${hk(st.name)}">${h(st.name)}</div>
                <div class="zl-col-2"><span class="zl-badge ${tagBadgeClass(st.kind)}">${h(st.kind)}</span></div>
                <div class="zl-col-3" style="display:flex;gap:4px;flex-wrap:wrap;">
                  ${st.roles.map((r) => `<span class="zl-badge ${roleBadgeClass(r)}">${h(r)}</span>`).join('')}
                  ${st.handoff ? '<span class="zl-badge green">HANDOFF</span>' : ''}
                </div>
                <div class="zl-col-2 zl-mono zl-cell-muted zl-trunc" title="${hk(st.stepLabels.join(', '))}">${h(st.stepLabels.join(', ') || '—')}</div>
                <div class="zl-col-1 zl-right">
                  <button type="button" class="zl-icon-btn" data-batch-store-lineage="${idx}" title="Data lineage for ${hk(st.name)}" aria-label="Data lineage for ${hk(st.name)}">${ICONS.lineage}</button>
                </div>
              </div>
            `).join('')}
          </div>
        </div>`
      : '<div class="zl-empty">No data stores were recorded for this batch flow.</div>';

    main.innerHTML = `
      <div class="zl-page">
        <div class="zl-detail-actions">
          <button type="button" class="zl-back-btn" id="zl-batch-back">← ${h(backLabel)}</button>
          <div class="zl-detail-actions-right">
            <button type="button" class="zl-back-btn" id="zl-batch-play-map">Play on Map →</button>
            ${cvEnabled ? `<button type="button" class="zl-back-btn" id="zl-batch-seq">${SEQ_ICON}<span>Sequence Diagram</span></button>` : ''}
            ${jclFile ? `<button type="button" class="zl-back-btn" id="zl-batch-prog-detail">Program Details</button>` : ''}
            ${cvEnabled && jclPath ? `<button type="button" class="zl-back-btn zl-code-btn-primary" id="zl-batch-source">${ICONS.code}<span>View JCL Source</span></button>` : ''}
            ${impactTarget ? `<button type="button" class="zl-back-btn" id="zl-batch-impact">Impact →</button>` : ''}
            ${nbTarget ? `<button type="button" class="zl-back-btn" id="zl-batch-neighborhood">Neighborhood</button>` : ''}
          </div>
        </div>
        <header class="zl-page-hdr">
          <div>
            <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:6px;">
              <span class="zl-badge ${isChain ? 'peach' : ''}">${isChain ? 'BATCH CHAIN' : 'BATCH JOB'}</span>
              <h1 class="zl-mono">${h(item.job)}</h1>
              ${tags.map((t) => `<span class="zl-badge ${tagBadgeClass(t)}">${h(t)}</span>`).join('')}
            </div>
            ${descText ? `<p>${h(descText)}</p>` : ''}
            <p class="zl-mono" style="font-size:12px;color:var(--frappe-subtext0);margin-top:6px;">
              ${steps.length} ${steps.length === 1 ? 'step' : 'steps'} · ${uniqueProgramCount} ${uniqueProgramCount === 1 ? 'program' : 'programs'} · ${stores.length} ${stores.length === 1 ? 'data store' : 'data stores'}${jclPath ? ` · ${cvEnabled ? `<button type="button" class="zl-path-btn" id="zl-batch-jcl-path" title="View source of ${hk(jclPath)}">${h(jclPath)}</button>` : h(jclPath)}` : ''}
            </p>
          </div>
        </header>

        <section class="zl-detail-sec" id="zl-batch-pipeline-sec">
          <h2>Step-by-Step Execution Pipeline (${steps.length})</h2>
          ${stepsHtml}
        </section>

        <section class="zl-detail-sec" id="zl-batch-stores-sec">
          <h2>All Data Stores Touched by This ${isChain ? 'Chain' : 'Job'} (${stores.length})</h2>
          ${storesHtml}
        </section>
      </div>
    `;

    // Top action bindings
    document.getElementById('zl-batch-back')?.addEventListener('click', () => backFn());
    document.getElementById('zl-batch-play-map')?.addEventListener('click', () => {
      if (flow?.id && flowById.has(flow.id)) S.playInMap(flow.id);
      else if (jclPath) S.openInMap('f:' + jclPath);
      else if (flow?.id) S.playInMap(flow.id);
    });
    document.getElementById('zl-batch-seq')?.addEventListener('click', (ev) => {
      if (typeof window.ZL_OPEN_SEQUENCE !== 'function') return;
      window.ZL_OPEN_SEQUENCE({
        job: flow?.id || item.job,
        path: jclPath,
        name: item.job,
        kind: item.kind || 'job',
        triggerEl: ev.currentTarget,
      });
    });
    document.getElementById('zl-batch-prog-detail')?.addEventListener('click', () => {
      if (!jclFile) return;
      S.renderProgramDetail?.(
        {
          path: jclFile.p,
          name: jclFile.name || jclFile.p.split('/').pop(),
          lang: (jclFile.l || jclFile.kind || 'JCL').toUpperCase(),
          desc: jclFile.d || '',
          loc: jclFile.loc || 0,
        },
        selfReturn,
        selfBackLabel
      );
    });
    const openJclSource = (triggerEl) => {
      if (jclPath) openCode(jclPath, { label: item.job, context: `Batch · ${item.job}`, triggerEl });
    };
    document.getElementById('zl-batch-source')?.addEventListener('click', (ev) => openJclSource(ev.currentTarget));
    document.getElementById('zl-batch-jcl-path')?.addEventListener('click', (ev) => openJclSource(ev.currentTarget));
    document.getElementById('zl-batch-impact')?.addEventListener('click', () => {
      if (impactTarget) window.ZL_OPEN_IMPACT?.(impactTarget);
    });
    document.getElementById('zl-batch-neighborhood')?.addEventListener('click', () => {
      if (nbTarget) window.ZL_OPEN_NEIGHBORHOOD?.(nbTarget);
    });

    // Step action bindings
    main.querySelectorAll('[data-step-inspect]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const st = steps[+btn.dataset.stepInspect];
        if (!st?.file) return;
        S.renderProgramDetail?.(
          {
            path: st.file.p,
            name: st.file.name || st.file.p.split('/').pop(),
            lang: (st.file.l || st.file.kind || '').toUpperCase(),
            desc: st.file.d || '',
            loc: st.file.loc || 0,
          },
          selfReturn,
          selfBackLabel
        );
      });
    });
    main.querySelectorAll('[data-step-code]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const st = steps[+btn.dataset.stepCode];
        if (st?.path) openCode(st.path, { label: st.memberName, context: `Batch · ${item.job} · ${st.stepLabel}`, triggerEl: btn });
      });
    });
    main.querySelectorAll('[data-step-map]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const st = steps[+btn.dataset.stepMap];
        if (st?.ref) S.openInMap(st.ref);
      });
    });
    main.querySelectorAll('[data-step-io-step]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const st = steps[+btn.dataset.stepIoStep];
        const list = btn.dataset.stepIoDir === 'out' ? st?.outputs : st?.inputs;
        const io = list?.[+btn.dataset.stepIoIdx];
        if (!io) return;
        if (io.resourceItem && typeof S.renderResourceDetail === 'function') {
          S.renderResourceDetail(io.resourceItem, selfReturn, selfBackLabel);
        } else {
          window.ZL_OPEN_LINEAGE?.(io.name);
        }
      });
    });

    // Data store table bindings
    bindRowActivation(main, '.zl-batch-store-row', (el) => {
      const st = stores[+el.dataset.storeIdx];
      if (!st) return;
      if (st.resourceItem && typeof S.renderResourceDetail === 'function') {
        S.renderResourceDetail(st.resourceItem, selfReturn, selfBackLabel);
      } else {
        window.ZL_OPEN_LINEAGE?.(st.name);
      }
    });
    main.querySelectorAll('[data-batch-store-lineage]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const st = stores[+btn.dataset.batchStoreLineage];
        if (st) window.ZL_OPEN_LINEAGE?.(st.name);
      });
    });
  }

  // ---------- View: Batch ----------
  function renderBatch() {
    const main = S.main;
    if (!main) return;

    const { items } = buildBatchItems();
    let activeKind = 'all', query = '', page = 1, sortKey = null, sortDir = 'asc';

    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Batch</h1>
            <p>JCL job flows and scheduled chains</p>
          </div>
          ${searchBoxHtml('zl-batch-search', 'Search job, tag, or description...')}
        </header>
        <div class="zl-filter-bar" id="zl-batch-pills">
          <button type="button" class="zl-filter-pill active" aria-pressed="true" data-kind="all">All (${items.length})</button>
          <button type="button" class="zl-filter-pill" aria-pressed="false" data-kind="job">Jobs (${items.filter((x) => x.kind === 'job').length})</button>
          <button type="button" class="zl-filter-pill" aria-pressed="false" data-kind="chain">Chains (${items.filter((x) => x.kind === 'chain').length})</button>
        </div>
        <div class="zl-table-scroll">
          <div class="zl-table-hdr">
            <button type="button" class="zl-sort-btn zl-col-2" data-sort="job" aria-sort="none"><span>Entry Name</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-4" data-sort="desc" aria-sort="none"><span>Description</span>${ICONS.sort}</button>
            <div class="zl-col-2">Tags</div>
            <button type="button" class="zl-sort-btn zl-col-2 right" data-sort="programs" aria-sort="none"><span>Steps · Progs</span>${ICONS.sort}</button>
            <div class="zl-col-2 zl-right">Action</div>
          </div>
          <div class="zl-table-body" id="zl-batch-body"></div>
        </div>
        <div class="zl-empty" id="zl-batch-empty" hidden>No batch flows match your current filter.</div>
        <div class="zl-pager">
          <span id="zl-batch-count"></span>
          <div class="zl-pager-btns" id="zl-batch-pager-btns">
            <button type="button" id="zl-batch-prev">← Prev</button>
            <span id="zl-batch-page"></span>
            <button type="button" id="zl-batch-next">Next →</button>
          </div>
        </div>
      </div>
    `;
    const body = document.getElementById('zl-batch-body');
    const empty = document.getElementById('zl-batch-empty');
    const countEl = document.getElementById('zl-batch-count');
    const pageEl = document.getElementById('zl-batch-page');
    const pagerBtns = document.getElementById('zl-batch-pager-btns');
    const prevBtn = document.getElementById('zl-batch-prev');
    const nextBtn = document.getElementById('zl-batch-next');

    function draw() {
      const q = query.trim().toLowerCase();
      let list = items.filter((r) => (activeKind === 'all' || r.kind === activeKind)
        && (!q || r.job.toLowerCase().includes(q) || r.desc.toLowerCase().includes(q) || r.tags.some((t) => t.toLowerCase().includes(q))));
      if (sortKey) {
        list = list.slice().sort((a, b) => {
          const cmp = sortKey === 'programs'
            ? (a.programs - b.programs) || (a.steps - b.steps)
            : String(a[sortKey]).localeCompare(String(b[sortKey]));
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
        const seqBtn = cvEnabled
          ? `<button type="button" class="zl-icon-btn zl-seq-icon-btn" data-batch-seq="${i}" title="${hk('Open sequence diagram for ' + r.job)}" aria-label="${hk('Open sequence diagram for ' + r.job)}">${SEQ_ICON}</button>`
          : '';
        const inspectBtn = `<button type="button" class="zl-icon-btn" data-batch-inspect="${i}" title="${hk('Inspect ' + r.job + ' step-by-step pipeline')}" aria-label="${hk('Inspect ' + r.job)}">${ICONS.search}</button>`;
        const codeBtn = cvEnabled
          ? (r.file
            ? `<button type="button" class="zl-icon-btn" data-batch-code="${i}" title="${hk('View source of ' + r.file)}" aria-label="${hk('View source of ' + r.job)}">${ICONS.code}</button>`
            : `<button type="button" class="zl-icon-btn" disabled title="Source path unavailable" aria-label="Source path unavailable">${ICONS.code}</button>`)
          : '';
        return `
        <div class="zl-row" tabindex="0" role="button" data-flow="${hk(r.id)}" title="${hk(r.job)} — ${r.steps} steps, ${r.programs} programs">
          <div class="zl-col-2"><span class="zl-badge zl-badge-trunc" title="${hk(r.job)}">${h(r.job)}</span></div>
          <div class="zl-col-4 zl-cell-title zl-trunc" title="${hk(r.desc)}">${h(r.desc)}</div>
          <div class="zl-col-2" style="display:flex;gap:4px;flex-wrap:wrap;">
            ${r.tags.map((t) => `<span class="zl-badge ${tagBadgeClass(t)}">${h(t)}</span>`).join('') || '<span class="zl-cell-muted">—</span>'}
          </div>
          <div class="zl-col-2 zl-right zl-mono zl-cell-muted">${r.steps} ${r.steps === 1 ? 'step' : 'steps'} · ${r.programs} ${r.programs === 1 ? 'prog' : 'progs'}</div>
          <div class="zl-col-2 zl-right">
            <div class="zl-icon-actions">
              ${seqBtn}
              <button type="button" class="zl-icon-btn" data-batch-map="${i}" title="Trace flow in map" aria-label="Trace flow in map">${ICONS.map}</button>
              ${inspectBtn}
              ${codeBtn}
            </div>
          </div>
        </div>
      `;
      }).join('');
      bindRowActivation(body, '.zl-row', (el) => S.playInMap(el.dataset.flow));
      body.querySelectorAll('[data-batch-seq]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.batchSeq];
          if (!r || typeof window.ZL_OPEN_SEQUENCE !== 'function') return;
          window.ZL_OPEN_SEQUENCE({
            job: r.id || r.job,
            path: r.file || '',
            name: r.job || r.id,
            kind: r.kind || 'job',
            triggerEl: btn,
          });
        });
      });
      body.querySelectorAll('[data-batch-map]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.batchMap];
          if (r) S.playInMap(r.id);
        });
      });
      body.querySelectorAll('[data-batch-code]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.batchCode];
          if (r && r.file) openCode(r.file, { label: r.job, context: `Batch · ${r.job}`, triggerEl: btn });
        });
      });
      body.querySelectorAll('[data-batch-inspect]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.batchInspect];
          if (!r) return;
          renderBatchDetail(r, renderBatch, 'Back to Batch');
        });
      });
      countEl.textContent = total ? `Showing ${start + 1}–${Math.min(start + PAGE_SIZE, total)} of ${total} flows` : '0 flows';
      pageEl.textContent = `Page ${page} of ${pages}`;
      pagerBtns.hidden = pages <= 1;
      prevBtn.disabled = page <= 1;
      nextBtn.disabled = page >= pages;
    }
    bindSearchBox('zl-batch-search', (val) => { query = val; page = 1; draw(); });
    main.querySelectorAll('#zl-batch-pills .zl-filter-pill').forEach((b) => {
      b.addEventListener('click', () => {
        activeKind = b.dataset.kind;
        page = 1;
        main.querySelectorAll('#zl-batch-pills .zl-filter-pill').forEach((x) => {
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

  S.renderBatchDetail = renderBatchDetail;
  S.registerView('batch', renderBatch);
})();
