// lucille: CRUD matrix data model, filtering, cell formatters, and CSV export.
(() => {
  'use strict';
  const C = window.ZL_CRUD;
  if (!C) return;
  const { SC, G, h, crud, LETTERS, validLetters, push, rowsOf, dispAt } = C;

  const getCrudState = () => C.crudState || (C.crudState = {
    query: '', kind: 'all', rows: 'all', axis: 'job', risk: 'all', procs: 'hide',
    widths: {}, rowPage: 1, colPage: 1,
  });

  const breakDots = (s) => (window.ZL_UTIL?.breakAtDots
    ? window.ZL_UTIL.breakAtDots(s)
    : h(s).replace(/\./g, '.<wbr>'));

  function storeTypeLabel(store) {
    if (!store) return '';
    if (store.dataset_type) return store.dataset_type;
    if (store.kind === 'table') return 'DB2 Table';
    if (store.kind === 'ims_segment') return 'IMS Segment';
    return '';
  }

  function typeBadgeHtml(store) {
    const label = storeTypeLabel(store);
    if (!label) return '<span class="zl-cell-muted">—</span>';
    let cls = 'zl-type-seq';
    if (label === 'VSAM') cls = 'zl-type-vsam';
    else if (label.startsWith('PDSE')) cls = 'zl-type-pdse';
    else if (label.startsWith('PDS')) cls = 'zl-type-pds';
    else if (label === 'DB2 Table') cls = 'zl-type-db2';
    else if (label === 'IMS Segment') cls = 'zl-type-ims';
    return `<span class="zl-crud-type-pill ${cls}">${h(label)}</span>`;
  }

  // column headers: a dataset keeps its last three name parts, more where two
  // shown columns would otherwise read the same
  function headers(stores) {
    const parts = stores.map((s) => (crud.stores[s].kind === 'dataset' ? crud.stores[s].name.split('.') : null));
    const keep = stores.map(() => 3);
    const label = (i) => (parts[i] ? parts[i].slice(-keep[i]).join('.') : crud.stores[stores[i]].name);
    for (let round = 0; round < 64; round += 1) {
      const seen = new Map();
      stores.forEach((_, i) => { const k = label(i); seen.set(k, [...(seen.get(k) || []), i]); });
      let grew = false;
      for (const same of seen.values()) {
        if (same.length < 2) continue;
        for (const i of same) if (parts[i] && keep[i] < parts[i].length) { keep[i] += 1; grew = true; }
      }
      if (!grew) break;
    }
    return new Map(stores.map((s, i) => [s, label(i)]));
  }

  // A step's cells as one row per DD (in line order), then a row for what
  // no DD names (tables, segments, control-card commands, literal datasets).
  // A map from before per-DD entries keeps one row per step.
  function ddRows(cells) {
    const rows = new Map();
    const other = new Map();
    const row = (dd) => { if (!rows.has(dd)) rows.set(dd, new Map()); return rows.get(dd); };
    const order = [];
    for (const c of cells) for (const d of c.dds || []) order.push([d.line || 0, d.dd]);
    order.sort((a, b) => a[0] - b[0] || a[1].localeCompare(b[1]));
    for (const [, dd] of order) row(dd);
    for (const c of cells) {
      if (!Array.isArray(c.dds)) { other.set(c.store, c); continue; }
      for (const d of c.dds) {
        row(d.dd).set(c.store, {
          store: c.store,
          disp: d.disp || '',
          disp_default: !!d.disp_default,
          disps: [{ dd: d.dd, coded: d.coded || '', effective: d.effective || '', line: d.line, inherited: d.inherited }],
          letters: d.letters || '',
          risk: d.risk || '',
          reasons: d.reasons || [],
        });
      }
      const cmds = (c.disps || []).filter((x) => !x.dd);
      if (!c.dds.length) other.set(c.store, c);
      else if (cmds.length) {
        other.set(c.store, { ...c, disp: '', disp_default: false, disps: cmds, letters: c.cmd_letters || '', risk: '', reasons: [] });
      }
    }
    const out = [...rows.entries()];
    if (other.size || !out.length) out.push(['', other]);
    return out;
  }

  // Build normalized step-grouped entries from crud.steps (or fallback from crud.cells / crud.disp
  // for older graphs lacking crud.steps).
  function allStepRows() {
    const jobSteps = new Map();
    if (Array.isArray(crud.steps) && crud.steps.length) {
      crud.steps.forEach((st, i) => {
        const m = st.member;
        if (!jobSteps.has(m)) jobSteps.set(m, []);
        const base = {
          member: m,
          stepKey: i,
          job: st.job || '',
          step: st.step || '',
          proc: st.proc || '',
          program: st.program || '',
          program_ref: st.program_ref || '',
        };
        for (const [dd, cellMap] of ddRows(st.cells || [])) jobSteps.get(m).push({ ...base, dd, cells: cellMap });
      });
      // a deck of several jobs names the job beside each step
      for (const rows of jobSteps.values()) {
        const jobs = new Set(rows.map((r) => r.job));
        if (jobs.size > 1) for (const r of rows) r.jobTag = r.job;
      }
    } else {
      // Fallback for older graph.json without crud.steps
      crud.members.forEach((mem, m) => {
        if (!['job', 'proc'].includes(mem.kind)) return;
        const byStep = new Map();
        for (const [, s, letters, lines] of rowsOf.get(m) || []) {
          const uses = dispAt.get(m + ',' + s) || [];
          if (uses.length) {
            for (const u of uses) {
              const stepName = u[0] || '';
              if (!byStep.has(stepName)) byStep.set(stepName, new Map());
              const cellMap = byStep.get(stepName);
              const existing = cellMap.get(s) || {
                store: s, disp: '', disp_default: false, disps: [], letters: letters || '', risk: '', reasons: [],
              };
              const text = u[2] || u[3] || '';
              if (!u[2] && u[3]) existing.disp_default = true;
              if (text && !existing.disp.split(' / ').includes(text)) {
                existing.disp = existing.disp ? `${existing.disp} / ${text}` : text;
              }
              existing.disps.push({ dd: u[1], coded: u[2], effective: u[3], line: u[4] });
              cellMap.set(s, existing);
            }
          } else {
            if (!byStep.has('')) byStep.set('', new Map());
            byStep.get('').set(s, {
              store: s, disp: '', disp_default: false, disps: [], letters: letters || '', risk: '', reasons: [], lines,
            });
          }
        }
        // crud.cells holds the job's letters, not each step's: where more
        // than one step uses a store, which step did what is not known
        const stepsOf = new Map();
        for (const cellMap of byStep.values()) {
          for (const s of cellMap.keys()) stepsOf.set(s, (stepsOf.get(s) || 0) + 1);
        }
        const list = [];
        for (const [stepName, cellMap] of byStep) {
          for (const [s, cell] of cellMap) {
            if (stepsOf.get(s) > 1 && cell.letters) {
              cellMap.set(s, { ...cell, job_letters: cell.letters, letters: '' });
            }
          }
          list.push({ member: m, stepKey: `${m}:${stepName}`, job: '', step: stepName, proc: '', dd: '', program: '', program_ref: '', cells: cellMap });
        }
        if (list.length) jobSteps.set(m, list);
      });
    }

    const progRows = new Map();
    crud.members.forEach((mem, m) => {
      if (mem.kind !== 'program') return;
      const cellMap = new Map();
      for (const [, s, letters, lines] of rowsOf.get(m) || []) {
        cellMap.set(s, {
          store: s, disp: '', disp_default: false, disps: [], letters: letters || '', risk: '', reasons: [], lines,
        });
      }
      if (cellMap.size) {
        progRows.set(m, [{
          member: m, stepKey: `p${m}`, job: '', step: '', proc: '', dd: '', program: mem.name, program_ref: mem.ref, cells: cellMap,
        }]);
      }
    });
    return { jobSteps, progRows };
  }

  // built the first time the matrix is drawn, not when the map loads
  let stepData = null;
  const STEP_DATA = () => stepData || (stepData = allStepRows());

  function riskMatches(risk) {
    const st = getCrudState();
    if (st.risk === 'all') return true;
    if (st.risk === 'red') return risk === 'red';
    return risk === 'red' || risk === 'yellow';
  }

  // the filtered matrix, kept while the filters stay the same: moving
  // between pages draws again without filtering again
  let modelKey = null;
  let modelCache = null;
  function filteredModel() {
    const st = getCrudState();
    const key = JSON.stringify([st.query.trim().toUpperCase(), st.kind, st.rows, st.risk, st.procs]);
    if (key !== modelKey) {
      modelCache = buildModel();
      modelKey = key;
    }
    return modelCache;
  }

  function buildModel() {
    const stState = getCrudState();
    const q = stState.query.trim().toUpperCase();
    const storeOk = (s) => stState.kind === 'all' || crud.stores[s].kind === stState.kind;
    const includeJobs = stState.rows === 'all' || stState.rows === 'job';
    const includeProgs = stState.rows === 'all' || stState.rows === 'program';

    const groups = [];
    const storeUsage = new Map();
    let redCount = 0;
    let yellowCount = 0;

    // program_ref -> stores a kept job step row already shows for it
    const shownUnderJobs = new Map();
    const addGroup = (m, rawRows, covered) => {
      const mem = crud.members[m];
      const keptRows = [];
      for (const r of rawRows) {
        const rowMatch = !q
          || mem.name.toUpperCase().includes(q)
          || r.step.toUpperCase().includes(q)
          || (r.job || '').toUpperCase().includes(q)
          || (r.proc || '').toUpperCase().includes(q)
          || (r.dd || '').toUpperCase().includes(q)
          || r.program.toUpperCase().includes(q);
        const keptCells = new Map();
        for (const [s, cell] of r.cells) {
          if (!storeOk(s)) continue;
          if (covered && covered.has(s)) continue;
          const st = crud.stores[s];
          const typeTxt = storeTypeLabel(st).toUpperCase();
          const storeMatch = !q || st.name.toUpperCase().includes(q) || typeTxt.includes(q);
          if (!rowMatch && !storeMatch) continue;
          if (cell.risk === 'red') redCount += 1;
          else if (cell.risk === 'yellow') yellowCount += 1;
          if (!riskMatches(cell.risk)) continue;
          keptCells.set(s, cell);
        }
        if (keptCells.size) {
          for (const s of keptCells.keys()) {
            storeUsage.set(s, (storeUsage.get(s) || 0) + 1);
            if (!covered && r.program_ref) push(shownUnderJobs, r.program_ref, s);
          }
          keptRows.push({ ...r, cells: keptCells });
        }
      }
      if (keptRows.length) {
        groups.push({ member: m, name: mem.name, kind: mem.kind, ref: mem.ref, rows: keptRows });
      }
    };

    crud.members.forEach((mem, m) => {
      // a PROC shows in the PROC column of the jobs that call it; on rows
      // of its own only when asked
      if (mem.kind === 'proc' && stState.procs !== 'show') return;
      if (['job', 'proc'].includes(mem.kind) && includeJobs && STEP_DATA().jobSteps.has(m)) {
        addGroup(m, STEP_DATA().jobSteps.get(m), null);
      }
    });
    // In "all" mode, a program's cell a kept job step row already shows is
    // left out; one the filter hid under its job stays on the program's row.
    crud.members.forEach((mem, m) => {
      if (mem.kind === 'program' && includeProgs && STEP_DATA().progRows.has(m)) {
        const covered = stState.rows === 'all' ? (shownUnderJobs.get(mem.ref) || new Set()) : new Set();
        addGroup(m, STEP_DATA().progRows.get(m), covered);
      }
    });
    groups.sort((a, b) => a.member - b.member);

    const stores = [...storeUsage.keys()].sort(
      (a, b) => (storeUsage.get(b) - storeUsage.get(a)) || crud.stores[a].name.localeCompare(crud.stores[b].name)
    );
    return { groups, stores, redCount, yellowCount };
  }

  function cellPlainText(cell) {
    if (!cell) return '';
    const parts = [];
    if (cell.disp) {
      parts.push(cell.disp);
    } else if ((cell.disps || []).length) {
      const cmds = [...new Set(cell.disps.map((d) => d.coded).filter(Boolean))];
      if (cmds.length) parts.push(cmds.join('; '));
    }
    if (cell.letters) parts.push([...cell.letters].join(', '));
    return parts.join(', ');
  }

  // the step as the matrix shows it: JOB.STEP in a deck of several jobs
  function stepLabel(row) {
    return row.jobTag && row.step ? `${row.jobTag}.${row.step}` : row.step;
  }

  function hasCodeViewer() {
    if (window.FLOORPLAN_FEATURES && typeof window.FLOORPLAN_FEATURES.codeViewer === 'boolean') {
      return window.FLOORPLAN_FEATURES.codeViewer;
    }
    return typeof window.ZL_OPEN_CODE === 'function';
  }

  const CODE_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>';

  const procPathByName = new Map();
  for (const f of G.files || []) {
    if (!f || !f.p) continue;
    const isProc = f.kind === 'proc' || /\.proc$/i.test(f.p);
    if (!isProc) continue;
    const nm = String(f.name || f.p.split('/').pop().replace(/\.[^.]+$/, '')).toUpperCase();
    if (nm && !procPathByName.has(nm)) procPathByName.set(nm, f.p);
  }
  const procPathFor = (name) => (name ? procPathByName.get(String(name).trim().toUpperCase()) || '' : '');

  function procTagHtml(row) {
    if (!row.proc) return '';
    if (hasCodeViewer()) {
      const pPath = procPathFor(row.proc);
      if (pPath) {
        return `<button type="button" class="zl-crud-step-tag zl-crud-proc-tag zl-crud-btn" data-crud-code="${SC.hk(pPath)}" data-crud-label="${SC.hk(row.proc)}" data-crud-ctx="${SC.hk(`PROC · ${row.proc}`)}" title="View PROC ${SC.hk(pPath)}" aria-label="View PROC ${SC.hk(row.proc)}">PROC ${h(row.proc)}</button>`;
      }
    }
    return `<span class="zl-crud-step-tag zl-crud-proc-tag" title="PROC ${SC.hk(row.proc)}">PROC ${h(row.proc)}</span>`;
  }

  function cellTooltip(group, row, store, cell) {
    const typeTxt = storeTypeLabel(store);
    const via = row.proc ? ` [PROC ${row.proc}]` : '';
    const who = row.step
      ? `${group.name}.${stepLabel(row)}${via}${row.program ? ` (${row.program})` : ''}`
      : group.name;
    const head = `${who} → ${store.name}${typeTxt ? ` [${typeTxt}]` : ''}`;
    const lines = [head];
    if ((cell.disps || []).length) {
      const ddText = cell.disps.map((d) => {
        const loc = d.dd ? `${d.dd}${d.line ? ` (line ${d.line})` : ''}` : (d.line ? `line ${d.line}` : '');
        let val;
        if (d.coded) val = d.effective && d.effective !== d.coded ? `${d.coded} (effective ${d.effective})` : d.coded;
        else if (d.inherited) val = 'no DISP coded: taken from the PROC DD (not expanded)';
        else val = `${d.effective} (no DISP coded: the JCL default)`;
        return loc ? `${loc}: ${val}` : val;
      }).join('; ');
      lines.push(`DISP: ${ddText}`);
    }
    if (cell.letters) {
      const known = validLetters(cell.letters);
      if (known.length) lines.push(`CRUD: ${known.map((x) => `${x} (${LETTERS[x]})`).join(', ')}`);
    } else if (cell.job_letters) {
      lines.push(`CRUD of the whole job (this map is older and does not say which step did what): ${[...cell.job_letters].join(', ')}`);
    } else if (cell.lines && cell.lines.length) {
      lines.push(`Lines: ${cell.lines.join(', ')}`);
    }
    for (const reason of cell.reasons || []) {
      lines.push(`${cell.risk === 'red' ? '⛔' : '⚠'} ${reason}`);
    }
    return lines.join('\n');
  }

  function cellInnerHtml(cell) {
    const pieces = [];
    if (cell.disp) {
      const cls = cell.disp_default ? 'zl-disp zl-disp-default' : 'zl-disp';
      pieces.push(`<span class="${cls}">${h(cell.disp)}</span>`);
    } else if ((cell.disps || []).length) {
      const firstCmd = (cell.disps.find((d) => d.coded) || {}).coded || 'SYSIN';
      const label = cell.letters ? 'SYSIN' : firstCmd.replace(/^IDCAMS\s+/, '');
      pieces.push(`<span class="zl-disp zl-disp-cmd">${h(label)}</span>`);
    }
    for (const ch of validLetters(cell.letters)) {
      pieces.push(`<span class="zl-crud-l zl-crud-${SC.hk(ch)}">${h(ch)}</span>`);
    }
    if (!pieces.length) return '';
    return `<span class="zl-crud-cell-inner">${pieces.join('<span class="zl-crud-sep">,</span>')}</span>`;
  }

  function renderCellTd(group, row, storeIdx, cell) {
    if (!cell) return '<td class="zl-crud-cell"></td>';
    const store = crud.stores[storeIdx];
    const riskCls = cell.risk === 'red' ? ' zl-crud-risk-red' : (cell.risk === 'yellow' ? ' zl-crud-risk-yellow' : '');
    const title = cellTooltip(group, row, store, cell);
    const inner = cellInnerHtml(cell);
    if (!hasCodeViewer()) {
      return `<td class="zl-crud-cell${riskCls}" title="${SC.hk(title)}">${inner}</td>`;
    }
    const dispLines = (cell.disps || []).map((d) => d.line).filter((n) => Number.isFinite(n) && n > 0);
    const progLines = (cell.lines || []).filter((n) => Number.isFinite(n) && n > 0);
    let targetPath = '';
    let targetLines = [];
    let fallbackQuery = '';
    if (dispLines.length && group.ref && group.ref.startsWith('f:')) {
      targetPath = group.ref.slice(2);
      targetLines = [...new Set(dispLines)];
    } else if (progLines.length && (row.program_ref || group.ref || '').startsWith('f:')) {
      targetPath = (row.program_ref || group.ref).slice(2);
      targetLines = [...new Set(progLines)];
    } else if ((row.program_ref || group.ref || '').startsWith('f:')) {
      targetPath = (row.program_ref || group.ref).slice(2);
      fallbackQuery = row.dd || store.name || '';
    }
    if (targetPath && (targetLines.length || fallbackQuery) && inner) {
      const ctx = `CRUD · ${cellPlainText(cell) || 'Access'} · ${store.name}`;
      const linesAttr = targetLines.length ? ` data-crud-lines="${SC.hk(targetLines.join(','))}"` : '';
      const queryAttr = !targetLines.length && fallbackQuery ? ` data-crud-query="${SC.hk(fallbackQuery)}"` : '';
      const ariaLoc = targetLines.length ? `at line ${targetLines[0]}` : `searching ${fallbackQuery}`;
      return `<td class="zl-crud-cell${riskCls}" title="${SC.hk(title)}"><button type="button" class="zl-crud-cell-btn" data-crud-code="${SC.hk(targetPath)}"${linesAttr}${queryAttr} data-crud-ctx="${SC.hk(ctx)}" aria-label="${SC.hk(`View source for ${group.name} accessing ${store.name} ${ariaLoc}`)}">${inner}</button></td>`;
    }
    return `<td class="zl-crud-cell${riskCls}" title="${SC.hk(title)}">${inner}</td>`;
  }

  function codeBtnHtml(ref, label, ctx) {
    if (!hasCodeViewer()) return '';
    if (!ref || !String(ref).startsWith('f:')) return '';
    const p = String(ref).slice(2);
    return `<button type="button" class="zl-crud-code-btn" data-crud-code="${SC.hk(p)}" data-crud-label="${SC.hk(label)}" data-crud-ctx="${SC.hk(ctx || label)}" title="View source of ${SC.hk(p)}" aria-label="View source of ${SC.hk(label)}">${CODE_ICON}</button>`;
  }

  function progHtml(row) {
    if (!row.program) return '<span class="zl-cell-muted">—</span>';
    if (row.program_ref) {
      return `<button type="button" class="zl-crud-btn" data-prog="${SC.hk(row.program_ref)}" title="${SC.hk(row.program_ref.slice(2))}: click for the impact of a change">${h(row.program)}</button>${codeBtnHtml(row.program_ref, row.program, `CRUD · ${row.program}`)}`;
    }
    return `<span class="zl-crud-prog-util" title="Utility / external program">${h(row.program)}</span>`;
  }

  function csv() {
    const stState = getCrudState();
    const { groups, stores } = filteredModel();
    // quoted, and a label a spreadsheet would read as a formula kept as text
    const q = (x) => `"${String(x).replace(/^[=+\-@\t\r]/, "'$&").replace(/"/g, '""')}"`;
    const lines = [];
    if (stState.axis === 'dataset') {
      const cols = [];
      for (const g of groups) {
        for (const r of g.rows) {
          const colLabel = r.step
            ? `${g.name} / ${stepLabel(r)}${r.proc ? ` [PROC ${r.proc}]` : ''} (${r.program || '?'})${r.dd ? ` ${r.dd}` : ''}`
            : g.name;
          cols.push({ label: colLabel, cells: r.cells });
        }
      }
      lines.push(['store', 'kind', 'dataset_type', ...cols.map((c) => c.label)].map(q).join(','));
      for (const s of stores) {
        const st = crud.stores[s];
        lines.push([st.name, st.kind, storeTypeLabel(st), ...cols.map((c) => {
          const cell = c.cells.get(s);
          const txt = cellPlainText(cell);
          return cell?.risk ? `${txt} [${cell.risk.toUpperCase()}]` : txt;
        })].map(q).join(','));
      }
    } else {
      lines.push([
        'job_or_member', 'kind', 'proc', 'step', 'program', 'dd',
        ...stores.map((s) => {
          const st = crud.stores[s];
          const t = storeTypeLabel(st);
          return t ? `${st.name} [${t}]` : st.name;
        }),
      ].map(q).join(','));
      for (const g of groups) {
        for (const r of g.rows) {
          lines.push([
            g.name, g.kind, r.proc || '', stepLabel(r), r.program, r.dd || '',
            ...stores.map((s) => {
              const cell = r.cells.get(s);
              const txt = cellPlainText(cell);
              return cell?.risk ? `${txt} [${cell.risk.toUpperCase()}]` : txt;
            }),
          ].map(q).join(','));
        }
      }
    }
    const blob = new Blob([lines.join('\r\n') + '\r\n'], { type: 'text/csv' });
    const filename = `${(G.project?.name || 'map').replace(/[^A-Za-z0-9_.-]+/g, '-')}-crud.csv`;
    if (window.ZL_UTIL?.downloadBlob) {
      window.ZL_UTIL.downloadBlob(blob, filename, 1000);
      return;
    }
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
  }

  Object.assign(C, {
    CODE_ICON,
    storeTypeLabel,
    typeBadgeHtml,
    headers,
    ddRows,
    allStepRows,
    STEP_DATA,
    riskMatches,
    filteredModel,
    buildModel,
    cellPlainText,
    stepLabel,
    breakDots,
    procPathFor,
    procTagHtml,
    cellTooltip,
    cellInnerHtml,
    renderCellTd,
    codeBtnHtml,
    progHtml,
    csv,
  });
})();
