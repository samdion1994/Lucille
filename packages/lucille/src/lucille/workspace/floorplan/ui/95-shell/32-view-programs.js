// lucille: Programs table and Program Detail views.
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
    links,
    codeMap,
    searchBoxHtml,
    bindSearchBox,
    formatLangLabel,
    updateSortHeaders,
    bindRowActivation,
    editorHref,
    openInMap,
    hasCodeViewer,
    openCode,
  } = S;

  // ---------- View: Programs & Program Detail ----------
  const progState = { activeLang: 'ALL', activeRuntime: 'ALL', query: '', page: 1, sortKey: null, sortDir: 'asc' };

  function getLiveServer() {
    if (SC?.exported) return null;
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

  function formatCount(n) {
    const v = Number(n);
    if (!Number.isFinite(v) || v < 0) return '';
    if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(1).replace(/\.0$/, '')}M`;
    if (v >= 1_000) return `${(v / 1_000).toFixed(1).replace(/\.0$/, '')}K`;
    return v.toLocaleString();
  }

  function formatRuns(n) {
    const v = Number(n);
    if (!Number.isFinite(v) || v < 0) return '';
    return `${formatCount(v)} ${v === 1 ? 'run' : 'runs'}`;
  }

  function runtimeOf(fileOrProg) {
    const rtRoot = (S.G || G || {}).runtime;
    if (!rtRoot || !rtRoot.hasStats) return null;
    if (fileOrProg?.runtime && typeof fileOrProg.runtime === 'object') return fileOrProg.runtime;
    const byName = rtRoot.byName || {};
    const rawName = String(fileOrProg?.name || '').trim().toUpperCase();
    if (rawName && byName[rawName]) return byName[rawName];
    const p = String(fileOrProg?.p || fileOrProg?.path || '');
    const stem = p.split('/').pop().replace(/\.[^.]+$/, '').toUpperCase();
    if (stem && byName[stem]) return byName[stem];
    return null;
  }

  function runtimeTierOf(rt) {
    if (!rt) return '';
    if (rt.dead || String(rt.tier || '').toLowerCase() === 'dead') return 'dead';
    const t = String(rt.tier || '').toLowerCase();
    if (t === 'hot' || t === 'warm' || t === 'cold') return t;
    return '';
  }

  function runtimeBadgeHtml(rt) {
    if (!rt) return '';
    const tier = runtimeTierOf(rt);
    if (!tier) return '';
    const hasExec = typeof rt.executions === 'number' && Number.isFinite(rt.executions);
    let label = '';
    let tooltip = '';
    if (tier === 'hot') {
      const cnt = hasExec ? formatCount(rt.executions) : '';
      label = cnt ? `Hot · ${cnt}` : 'Hot';
      tooltip = hasExec ? `High traffic · ${formatRuns(rt.executions)} observed` : 'High traffic in production';
    } else if (tier === 'warm') {
      label = hasExec ? formatRuns(rt.executions) : 'Active';
      tooltip = hasExec ? `${formatRuns(rt.executions)} observed in production` : 'Active in production';
    } else if (tier === 'cold') {
      label = hasExec ? formatRuns(rt.executions) : 'Low traffic';
      tooltip = hasExec ? `${formatRuns(rt.executions)} observed in production` : 'Low traffic in production';
    } else {
      label = 'Unused';
      tooltip = '0 production runs observed';
    }
    return `<span class="zl-badge zl-rt-badge zl-rt-${hk(tier)}" data-rt-tier="${hk(tier)}" title="${hk(tooltip)}">${h(label)}</span>`;
  }

  // ---------- Safe Markdown-to-HTML Renderer for Program Spec Modal ----------
  function renderInlineMd(raw) {
    const text = String(raw ?? '');
    const parts = text.split(/(`[^`]+`)/g);
    return parts.map((part) => {
      if (part.length >= 2 && part.startsWith('`') && part.endsWith('`')) {
        return `<code class="zl-spec-inline-code">${h(part.slice(1, -1))}</code>`;
      }
      let safe = h(part);
      safe = safe.replace(/\*\*([^*\n]+?)\*\*/g, '<strong>$1</strong>');
      safe = safe.replace(/(^|[\s(])\*([^\s*][^*\n]*?[^\s*]|[^\s*])\*(?=$|[\s.,;:!?)])/g, '$1<em>$2</em>');
      return safe;
    }).join('');
  }

  function parseMdTableRow(line) {
    let s = String(line || '').trim();
    if (s.startsWith('|')) s = s.slice(1);
    if (s.endsWith('|')) s = s.slice(0, -1);
    return s.split('|').map((c) => c.trim());
  }

  function isMdTableSep(line) {
    const cells = parseMdTableRow(line);
    return cells.length > 0 && cells.every((c) => /^:?-{2,}:?$/.test(c));
  }

  function renderSpecMarkdown(md) {
    const lines = String(md || '').split(/\r?\n/);
    const out = [];
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];
      const trimmed = line.trim();
      if (!trimmed) {
        i += 1;
        continue;
      }

      // Fenced code block
      if (/^```/.test(trimmed)) {
        const buf = [];
        i += 1;
        while (i < lines.length && !/^```/.test(lines[i].trim())) {
          buf.push(lines[i]);
          i += 1;
        }
        if (i < lines.length) i += 1;
        out.push(`<pre class="zl-spec-code-block"><code>${h(buf.join('\n'))}</code></pre>`);
        continue;
      }

      // Headings (# .. ####)
      const hMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
      if (hMatch) {
        const lvl = hMatch[1].length;
        const tag = `h${Math.min(6, lvl + 2)}`;
        out.push(`<${tag} class="zl-spec-h${lvl}">${renderInlineMd(hMatch[2].trim())}</${tag}>`);
        i += 1;
        continue;
      }

      // Horizontal rule
      if (/^(?:---+|\*\*\*+|___+)$/.test(trimmed)) {
        out.push('<hr class="zl-spec-hr">');
        i += 1;
        continue;
      }

      // Markdown pipe table
      if (trimmed.includes('|') && i + 1 < lines.length && isMdTableSep(lines[i + 1])) {
        const headerCells = parseMdTableRow(trimmed);
        i += 2;
        const bodyRows = [];
        while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
          bodyRows.push(parseMdTableRow(lines[i]));
          i += 1;
        }
        const thead = `<thead><tr>${headerCells.map((c) => `<th>${renderInlineMd(c)}</th>`).join('')}</tr></thead>`;
        const tbody = bodyRows.length
          ? `<tbody>${bodyRows.map((row) => `<tr>${headerCells.map((_, idx) => `<td>${renderInlineMd(row[idx] ?? '')}</td>`).join('')}</tr>`).join('')}</tbody>`
          : '';
        out.push(`<div class="zl-spec-table-wrap"><table class="zl-spec-table">${thead}${tbody}</table></div>`);
        continue;
      }

      // Unordered list
      if (/^[-*+]\s+/.test(trimmed)) {
        const items = [];
        while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
          items.push(lines[i].replace(/^\s*[-*+]\s+/, '').trim());
          i += 1;
        }
        out.push(`<ul class="zl-spec-list">${items.map((it) => `<li>${renderInlineMd(it)}</li>`).join('')}</ul>`);
        continue;
      }

      // Ordered list
      if (/^\d+\.\s+/.test(trimmed)) {
        const items = [];
        while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
          items.push(lines[i].replace(/^\s*\d+\.\s+/, '').trim());
          i += 1;
        }
        out.push(`<ol class="zl-spec-list">${items.map((it) => `<li>${renderInlineMd(it)}</li>`).join('')}</ol>`);
        continue;
      }

      // Blockquote
      if (/^>\s?/.test(trimmed)) {
        const qLines = [];
        while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
          qLines.push(lines[i].replace(/^\s*>\s?/, ''));
          i += 1;
        }
        out.push(`<blockquote class="zl-spec-quote">${renderInlineMd(qLines.join(' '))}</blockquote>`);
        continue;
      }

      // Paragraph
      const pLines = [];
      while (
        i < lines.length
        && lines[i].trim()
        && !/^```/.test(lines[i].trim())
        && !/^#{1,4}\s+/.test(lines[i].trim())
        && !/^\s*[-*+]\s+/.test(lines[i])
        && !/^\s*\d+\.\s+/.test(lines[i])
        && !/^\s*>\s?/.test(lines[i])
        && !(lines[i].includes('|') && i + 1 < lines.length && isMdTableSep(lines[i + 1]))
      ) {
        pLines.push(lines[i].trim());
        i += 1;
      }
      if (pLines.length) {
        out.push(`<p class="zl-spec-p">${renderInlineMd(pLines.join(' '))}</p>`);
      } else {
        i += 1;
      }
    }

    return `<div class="zl-spec-md">${out.join('')}</div>`;
  }

  // ---------- Program Spec Modal (gated by hasCodeViewer() + live server) ----------
  let specModalEl = null;
  let specFetchSeq = 0;
  let specPrevFocus = null;
  let specCurrent = { target: '', name: '', markdown: '', mode: 'formatted' };

  function closeSpecModal() {
    if (!specModalEl) return;
    specModalEl.hidden = true;
    const prev = specPrevFocus;
    specPrevFocus = null;
    if (prev && typeof prev.focus === 'function' && prev.isConnected !== false) {
      try { prev.focus(); } catch { /* ignore */ }
    }
  }

  function renderSpecBody() {
    if (!specModalEl) return;
    const bodyEl = specModalEl.querySelector('#zl-spec-body');
    const fmtBtn = specModalEl.querySelector('#zl-spec-view-formatted');
    const mdBtn = specModalEl.querySelector('#zl-spec-view-markdown');
    const isMd = specCurrent.mode === 'markdown';
    if (fmtBtn) {
      fmtBtn.classList.toggle('active', !isMd);
      fmtBtn.setAttribute('aria-pressed', String(!isMd));
    }
    if (mdBtn) {
      mdBtn.classList.toggle('active', isMd);
      mdBtn.setAttribute('aria-pressed', String(isMd));
    }
    if (!bodyEl) return;
    if (!specCurrent.markdown) {
      bodyEl.innerHTML = '<div class="zl-empty">Specification returned no content.</div>';
      return;
    }
    bodyEl.innerHTML = isMd
      ? `<pre class="zl-spec-pre">${h(specCurrent.markdown)}</pre>`
      : renderSpecMarkdown(specCurrent.markdown);
  }

  function ensureSpecModal() {
    if (specModalEl && specModalEl.isConnected !== false) return specModalEl;
    if (typeof document === 'undefined' || !document.body) return null;
    specModalEl = document.getElementById('zl-spec-modal');
    if (!specModalEl) {
      specModalEl = document.createElement('div');
      specModalEl.id = 'zl-spec-modal';
      specModalEl.className = 'zl-spec-backdrop';
      specModalEl.setAttribute('role', 'dialog');
      specModalEl.setAttribute('aria-modal', 'true');
      specModalEl.setAttribute('aria-labelledby', 'zl-spec-title');
      specModalEl.hidden = true;
      specModalEl.innerHTML = `
        <div class="zl-spec-dialog">
          <div class="zl-spec-hdr">
            <div>
              <h2 id="zl-spec-title">Program Spec</h2>
              <div class="zl-mono zl-spec-sub" id="zl-spec-sub"></div>
            </div>
            <div class="zl-spec-controls">
              <div class="zl-spec-mode-group" role="group" aria-label="Specification view mode">
                <button type="button" class="zl-spec-mode-btn active" id="zl-spec-view-formatted" data-spec-view="formatted" aria-pressed="true" disabled>Formatted</button>
                <button type="button" class="zl-spec-mode-btn" id="zl-spec-view-markdown" data-spec-view="markdown" aria-pressed="false" disabled>Markdown</button>
              </div>
              <button type="button" class="zl-copy-btn" id="zl-spec-copy" disabled>Copy Markdown</button>
              <button type="button" class="zl-back-btn" id="zl-spec-download" disabled>Download .md</button>
              <button type="button" class="zl-back-btn" id="zl-spec-close" aria-label="Close specification preview">×</button>
            </div>
          </div>
          <div class="zl-spec-body" id="zl-spec-body"></div>
        </div>
      `;
      document.body.appendChild(specModalEl);
      specModalEl.addEventListener('click', (ev) => {
        if (ev.target === specModalEl) closeSpecModal();
      });
      specModalEl.querySelector('#zl-spec-close')?.addEventListener('click', closeSpecModal);
      specModalEl.querySelector('#zl-spec-view-formatted')?.addEventListener('click', () => {
        if (!specCurrent.markdown) return;
        specCurrent.mode = 'formatted';
        renderSpecBody();
      });
      specModalEl.querySelector('#zl-spec-view-markdown')?.addEventListener('click', () => {
        if (!specCurrent.markdown) return;
        specCurrent.mode = 'markdown';
        renderSpecBody();
      });
      specModalEl.querySelector('#zl-spec-copy')?.addEventListener('click', (ev) => {
        if (specCurrent.markdown) S.copyText(specCurrent.markdown, ev.currentTarget);
      });
      specModalEl.querySelector('#zl-spec-download')?.addEventListener('click', () => {
        if (!specCurrent.markdown) return;
        const safeName = String(specCurrent.name || 'program').toLowerCase().replace(/[^a-z0-9._-]+/g, '-') + '.spec.md';
        const blob = new Blob([specCurrent.markdown], { type: 'text/markdown;charset=utf-8' });
        if (typeof window.ZL_UTIL?.downloadBlob === 'function') {
          window.ZL_UTIL.downloadBlob(blob, safeName);
          return;
        }
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = safeName;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 4000);
      });
      window.addEventListener('keydown', (ev) => {
        if (ev.key === 'Escape' && specModalEl && !specModalEl.hidden) {
          ev.preventDefault?.();
          closeSpecModal();
        }
      });
    }
    return specModalEl;
  }

  async function openSpecModal(prog, triggerEl) {
    const srv = getLiveServer();
    if (!hasCodeViewer() || !srv) return;
    const modal = ensureSpecModal();
    if (!modal) return;
    specPrevFocus = triggerEl || document.activeElement;
    specCurrent = { target: prog.path, name: prog.name || prog.path, markdown: '', mode: 'formatted' };
    const subEl = modal.querySelector('#zl-spec-sub');
    const bodyEl = modal.querySelector('#zl-spec-body');
    const copyBtn = modal.querySelector('#zl-spec-copy');
    const dlBtn = modal.querySelector('#zl-spec-download');
    const fmtBtn = modal.querySelector('#zl-spec-view-formatted');
    const mdBtn = modal.querySelector('#zl-spec-view-markdown');
    if (subEl) subEl.textContent = `${prog.name || prog.path} · ${prog.path}`;
    if (copyBtn) copyBtn.disabled = true;
    if (dlBtn) dlBtn.disabled = true;
    if (fmtBtn) {
      fmtBtn.disabled = true;
      fmtBtn.classList.add('active');
      fmtBtn.setAttribute('aria-pressed', 'true');
    }
    if (mdBtn) {
      mdBtn.disabled = true;
      mdBtn.classList.remove('active');
      mdBtn.setAttribute('aria-pressed', 'false');
    }
    if (bodyEl) bodyEl.innerHTML = '<div class="zl-spec-loading">Generating program spec…</div>';
    modal.hidden = false;
    const seq = ++specFetchSeq;
    try {
      const headers = {};
      const token = getAuthToken(srv);
      if (token) headers['X-Floorplan-Token'] = token;
      const url = `/api/spec?target=${encodeURIComponent(prog.path)}&format=markdown`;
      const res = await fetch(url, { method: 'GET', headers, cache: 'no-store' });
      let data = {};
      if (typeof res.text === 'function') {
        const txt = await res.text();
        if (txt) {
          try { data = JSON.parse(txt); } catch { data = { error: txt }; }
        }
      } else if (typeof res.json === 'function') {
        data = await res.json();
      }
      if (seq !== specFetchSeq) return;
      if (!res.ok) throw new Error(data?.error || `Request failed (${res.status})`);
      const md = String(data?.markdown || '');
      specCurrent.markdown = md;
      if (copyBtn) copyBtn.disabled = !md;
      if (dlBtn) dlBtn.disabled = !md;
      if (fmtBtn) fmtBtn.disabled = !md;
      if (mdBtn) mdBtn.disabled = !md;
      renderSpecBody();
    } catch (err) {
      if (seq !== specFetchSeq) return;
      if (bodyEl) {
        bodyEl.innerHTML = `<div class="zl-mock-error-box" role="alert"><strong>Could not generate specification:</strong> ${h(err?.message || 'Unknown error')}</div>`;
      }
    }
  }

  // ---------- Relationship Helpers (delegate to S.rel with isolated fallbacks) ----------
  function getRel() {
    return S.rel || (typeof window !== 'undefined' && window.ZL_REL) || null;
  }

  function normStem(raw) {
    return String(raw || '').replace(/^f:/, '').split('/').pop().replace(/\.[^.]+$/, '').toUpperCase();
  }

  function progFromFile(f) {
    return {
      path: f.p,
      name: f.name || (f.p || '').split('/').pop(),
      lang: (f.l || f.k || f.kind || '').toUpperCase(),
      desc: f.d || '',
      loc: f.loc || 0,
    };
  }

  function resolveDomainOf(progPath, progFile) {
    const rel = getRel();
    if (typeof rel?.domainOf === 'function') {
      return rel.domainOf(progPath) || null;
    }
    const nodeList = S.nodes || G.nodes || [];
    if (!nodeList.length) return null;
    const nodeById = new Map();
    for (const n of nodeList) if (n && n.id) nodeById.set(n.id, n);
    let curId = progFile?.n || progFile?.parent || '';
    if (!curId) {
      const fileNode = nodeById.get('f:' + progPath) || nodeById.get(progPath);
      curId = fileNode?.parent || '';
    }
    const seen = new Set();
    let topNode = null;
    while (curId && !seen.has(curId)) {
      seen.add(curId);
      const node = nodeById.get(curId) || nodeById.get(String(curId).replace(/^n:/, ''));
      if (!node) break;
      topNode = node;
      if (String(node.id || '').startsWith('area.')) {
        return { id: node.id, label: node.label || node.id, summary: node.summary || node.d || '' };
      }
      curId = node.parent && node.parent !== 'root' ? node.parent : '';
    }
    if (topNode && topNode.id) {
      return { id: topNode.id, label: topNode.label || topNode.id, summary: topNode.summary || topNode.d || '' };
    }
    return null;
  }

  function resolveCallersOf(progPath, progName, fileByPath) {
    const rel = getRel();
    if (typeof rel?.callersOf === 'function') {
      return rel.callersOf(progPath) || [];
    }
    const byPath = new Map();
    const targetStem = normStem(progName || progPath);
    const callKinds = new Set(['call', 'exec', 'run', 'link', 'xctl', 'step']);
    const addCaller = (callerPath, via, rawLines) => {
      if (!callerPath || callerPath === progPath) return;
      const cf = fileByPath.get(callerPath);
      const existing = byPath.get(callerPath);
      const lineNums = (Array.isArray(rawLines) ? rawLines : [])
        .map((n) => parseInt(n, 10))
        .filter((n) => Number.isFinite(n) && n > 0);
      if (existing) {
        if ((!existing.via || existing.via === 'CALL') && via) existing.via = via;
        const set = new Set(existing.lines);
        for (const ln of lineNums) set.add(ln);
        existing.lines = [...set].sort((a, b) => a - b);
        return;
      }
      byPath.set(callerPath, {
        path: callerPath,
        name: cf?.name || callerPath.split('/').pop(),
        lang: (cf?.l || cf?.kind || '').toUpperCase(),
        via: via || 'CALL',
        lines: [...new Set(lineNums)].sort((a, b) => a - b),
        ref: 'f:' + callerPath,
      });
    };
    for (const l of links) {
      if (!l || l.b !== 'f:' + progPath || !l.a || !l.a.startsWith('f:')) continue;
      const lk = String(l.k || '').toLowerCase();
      if (!callKinds.has(lk)) continue;
      const cp = l.a.slice(2);
      const cf = fileByPath.get(cp);
      const isJcl = cf
        ? (cf.kind === 'job' || String(cf.l || '').toUpperCase() === 'JCL' || /\.(jcl|proc)$/i.test(cp))
        : /\.(jcl|proc)$/i.test(cp);
      const via = l.via || (isJcl ? 'JCL EXEC' : (lk === 'call' ? 'CALL' : lk.toUpperCase()));
      addCaller(cp, via, l.lines || []);
    }
    for (const [callerPath, cd] of Object.entries(codeMap || {})) {
      if (!cd || !Array.isArray(cd.calls)) continue;
      for (const c of cd.calls) {
        const cName = Array.isArray(c) ? c[0] : (c?.name || c?.target || '');
        const cLines = Array.isArray(c) ? c[1] : (c?.lines || []);
        const cTarget = Array.isArray(c) ? (c[2] || '') : (c?.target || '');
        const cVia = Array.isArray(c) ? (c[3] || '') : (c?.via || '');
        if (cTarget === progPath || (targetStem && normStem(cName) === targetStem)) {
          addCaller(callerPath, cVia || 'CALL', cLines);
        }
      }
    }
    return [...byPath.values()];
  }

  function resolveIncludersOf(progPath, progName, fileByPath) {
    const rel = getRel();
    if (typeof rel?.includersOf === 'function') {
      return rel.includersOf(progPath) || [];
    }
    const byPath = new Map();
    const targetStem = normStem(progName || progPath);
    const incKinds = new Set(['include', 'copy', 'uses']);
    const addIncluder = (srcPath, via, rawLines) => {
      if (!srcPath || srcPath === progPath) return;
      const sf = fileByPath.get(srcPath);
      const existing = byPath.get(srcPath);
      const lineNums = (Array.isArray(rawLines) ? rawLines : [])
        .map((n) => parseInt(n, 10))
        .filter((n) => Number.isFinite(n) && n > 0);
      if (existing) {
        const set = new Set(existing.lines);
        for (const ln of lineNums) set.add(ln);
        existing.lines = [...set].sort((a, b) => a - b);
        return;
      }
      byPath.set(srcPath, {
        path: srcPath,
        name: sf?.name || srcPath.split('/').pop(),
        lang: (sf?.l || sf?.kind || '').toUpperCase(),
        via: via || 'COPY',
        lines: [...new Set(lineNums)].sort((a, b) => a - b),
        ref: 'f:' + srcPath,
      });
    };
    for (const l of links) {
      if (!l || l.b !== 'f:' + progPath || !l.a || !l.a.startsWith('f:')) continue;
      const lk = String(l.k || '').toLowerCase();
      if (!incKinds.has(lk)) continue;
      addIncluder(l.a.slice(2), l.via || (lk === 'include' ? 'INCLUDE' : 'COPY'), l.lines || []);
    }
    for (const [srcPath, cd] of Object.entries(codeMap || {})) {
      if (!cd || !Array.isArray(cd.copies)) continue;
      for (const c of cd.copies) {
        const cName = Array.isArray(c) ? c[0] : (c?.name || '');
        const cLines = Array.isArray(c) ? c[1] : (c?.lines || []);
        const cTarget = Array.isArray(c) ? (c[2] || '') : (c?.target || '');
        if (cTarget === progPath || (targetStem && normStem(cName) === targetStem)) {
          addIncluder(srcPath, (c && !Array.isArray(c) && c.via) || 'COPY', cLines);
        }
      }
    }
    return [...byPath.values()];
  }

  function resolveEntryPointsFor(progPath, progName, fileByPath) {
    const rel = getRel();
    if (typeof rel?.entryPointsFor === 'function') {
      return rel.entryPointsFor(progPath) || [];
    }
    // Lightweight fallback BFS across callers + includers when S.rel is not loaded
    const dist = new Map([[progPath, 0]]);
    const queue = [progPath];
    while (queue.length) {
      const cur = queue.shift();
      const d = dist.get(cur) || 0;
      if (d >= 4) continue;
      const cf = fileByPath.get(cur);
      const cname = cf?.name || (cur === progPath ? progName : cur.split('/').pop());
      const parents = [
        ...resolveCallersOf(cur, cname, fileByPath),
        ...resolveIncludersOf(cur, cname, fileByPath),
      ];
      for (const p of parents) {
        if (p.path && !dist.has(p.path)) {
          dist.set(p.path, d + 1);
          queue.push(p.path);
        }
      }
    }
    const out = [];
    const seen = new Set();
    for (const r of (S.routes || G.routes || [])) {
      if (!r || !r.f || !dist.has(r.f)) continue;
      const label = r.p || r.f.split('/').pop();
      const key = 'transaction:' + label;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({ kind: 'transaction', id: label, label, desc: r.d || '', file: r.f, hops: dist.get(r.f), route: r });
    }
    for (const s of (S.screens || G.screens || [])) {
      if (!s) continue;
      let hops = null;
      if (s.file && dist.has(s.file)) hops = dist.get(s.file);
      else {
        for (const b of (s.behind || [])) {
          if (b?.id?.startsWith('f:') && dist.has(b.id.slice(2))) {
            const hDist = dist.get(b.id.slice(2));
            if (hops === null || hDist < hops) hops = hDist;
          }
        }
      }
      if (hops === null) continue;
      const label = s.name || s.url || 'Screen';
      const key = 'screen:' + (s.id || s.url || label);
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({ kind: 'screen', id: s.id || s.url || label, label, desc: s.description || '', file: s.file || '', hops, screen: s });
    }
    const batchFlows = typeof S.getDeduplicatedBatchFlows === 'function' ? S.getDeduplicatedBatchFlows() : [];
    for (const bf of batchFlows) {
      if (!bf || !bf.id) continue;
      let hops = null;
      if (bf.about && dist.has(bf.about)) hops = dist.get(bf.about);
      for (const st of (bf.steps || [])) {
        if (st?.ref?.startsWith('f:') && dist.has(st.ref.slice(2))) {
          const hDist = dist.get(st.ref.slice(2));
          if (hops === null || hDist < hops) hops = hDist;
        }
      }
      if (hops === null) continue;
      const label = bf.id.replace(/^(all\.)?(job|chain)\./, '');
      const key = 'batch:' + bf.id;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({ kind: 'batch', id: bf.id, label, desc: bf.title || bf.description || '', file: bf.about || '', hops, flow: bf });
    }
    return out.sort((a, b) => (a.hops - b.hops) || String(a.label).localeCompare(String(b.label)));
  }

  function resolveResourceItem(name, kindHint, resCatalog) {
    const rel = getRel();
    if (typeof rel?.findResourceItem === 'function') {
      return rel.findResourceItem(name, kindHint) || null;
    }
    const raw = String(name || '').trim();
    if (!raw) return null;
    const up = raw.toUpperCase();
    const stripped = up.replace(/^N:EXT\.[A-Z0-9_]+\./, '').replace(/^N:DR\.[A-Z0-9_]+\./, '').replace(/^RES:/, '');
    const hint = String(kindHint || '').toUpperCase();
    const items = Array.isArray(resCatalog) ? resCatalog : [];
    const kindScore = (it) => {
      if (!hint) return 0;
      const t = String(it.type || '').toUpperCase();
      if (hint.includes('DB2') || hint.includes('SQL') || hint.includes('TABLE')) return t === 'DB2' ? 2 : 0;
      if (hint.includes('IMS') || hint.includes('SEG') || hint.includes('DBD')) return t === 'IMS' ? 2 : 0;
      if (hint.includes('CICS')) return t === 'CICS' ? 2 : 0;
      if (hint.includes('VSAM') || hint.includes('DATASET') || hint.includes('FILE')) return (t === 'VSAM' || t === 'CICS') ? 2 : 0;
      return 0;
    };
    let best = null;
    let bestScore = -1;
    for (const it of items) {
      if (!it) continue;
      const itName = String(it.name || '').toUpperCase();
      const itId = String(it.id || '').toUpperCase();
      const itIdStrip = itId.replace(/^N:EXT\.[A-Z0-9_]+\./, '').replace(/^N:DR\.[A-Z0-9_]+\./, '');
      const cicsMatch = Array.isArray(it.dataset?.cics_files)
        && it.dataset.cics_files.some((cf) => String(cf || '').toUpperCase() === up || String(cf || '').toUpperCase() === stripped);
      let matchScore = 0;
      if (itName === up || itName === stripped) matchScore = 10;
      else if (itId && (itId === up || itIdStrip === stripped)) matchScore = 9;
      else if (cicsMatch) matchScore = 8;
      else if (itName && (itName.endsWith('.' + stripped) || stripped.endsWith('.' + itName))) matchScore = 6;
      if (matchScore > 0) {
        const total = matchScore + kindScore(it);
        if (total > bestScore) {
          bestScore = total;
          best = it;
        }
      }
    }
    return best;
  }

  function renderProgramDetail(prog, returnFn, backLabel = 'Back to Programs') {
    const main = S.main;
    if (!main) return;
    const cvEnabled = hasCodeViewer();
    const isLiveServer = Boolean(getLiveServer());
    const progFile = files.find((f) => f.p === prog.path);
    const progRt = runtimeOf(progFile || prog);
    const code = codeMap[prog.path] || {};
    const calls = code.calls || [];
    const copies = code.copies || [];
    const dataRefs = code.data || [];
    const rulesRaw = (G.rules || {})[prog.path];
    const rules = Array.isArray(rulesRaw) ? rulesRaw : (rulesRaw?.rules || []);
    const hot = (G.architect?.hot || []).find((x) => x.ref === 'f:' + prog.path);
    const fileByPath = new Map(files.map((f) => [f.p, f]));
    const fileByName = new Map();
    for (const f of files) if (f && f.name) fileByName.set(String(f.name).toUpperCase(), f.p);
    const inCrud = (G.crud?.members || []).some((m) => m.ref === 'f:' + prog.path || m.name === prog.name);
    const dom = resolveDomainOf(prog.path, progFile);
    const callers = resolveCallersOf(prog.path, prog.name, fileByPath);
    const includers = resolveIncludersOf(prog.path, prog.name, fileByPath);
    const entryPoints = resolveEntryPointsFor(prog.path, prog.name, fileByPath);
    const rel = getRel();
    const miniNb = typeof rel?.neighborhoodOf === 'function' ? rel.neighborhoodOf('f:' + prog.path, 1) : null;
    const miniNbHasNeighbors = Boolean(
      miniNb && ((miniNb.upstream && miniNb.upstream.length) || (miniNb.downstream && miniNb.downstream.length))
    );
    const miniNbSvg = miniNbHasNeighbors && typeof rel?.renderNeighborhoodSvg === 'function'
      ? rel.renderNeighborhoodSvg(miniNb, { compact: true, maxHops: 1 })
      : '';
    const resCatalog = typeof S.resourceItems === 'function' ? S.resourceItems() : [];
    const dataRows = dataRefs.map((d) => {
      const name = Array.isArray(d) ? d[0] : (d.name || '');
      const kind = Array.isArray(d) ? d[1] : (d.kind || '');
      const access = Array.isArray(d) ? d[2] : (d.access || '');
      const rawLines = Array.isArray(d) ? d[3] : (d.lines || []);
      const hasLines = Array.isArray(rawLines) && rawLines.length > 0;
      const resItem = resolveResourceItem(name, kind, resCatalog);
      return { name, kind, access, rawLines, hasLines, resItem };
    });
    const fmtLines = (arr) => (Array.isArray(arr) && arr.length ? `${arr.length === 1 ? 'Line' : 'Lines'} ${arr.join(', ')}` : '');
    const lineChipsHtml = (arr, targetPath, ctxPrefix) => {
      if (!cvEnabled) {
        const txt = fmtLines(arr);
        return txt ? h(txt) : '—';
      }
      if (!Array.isArray(arr) || !arr.length) return '<span class="zl-cell-muted">—</span>';
      const nums = arr.map((n) => parseInt(n, 10)).filter((n) => Number.isFinite(n) && n > 0);
      if (!nums.length) return '<span class="zl-cell-muted">—</span>';
      const shown = nums.slice(0, 6).map((ln) => `<button type="button" class="zl-line-chip" data-prog-line="${ln}" data-prog-line-path="${hk(targetPath)}" data-prog-line-ctx="${hk(`${ctxPrefix} · L${ln}`)}" title="View line ${ln} in ${hk(targetPath)}" aria-label="View line ${ln} in source">L${ln}</button>`);
      const extra = nums.length > 6 ? `<span class="zl-cell-muted" style="font-size:11px;">+${nums.length - 6}</span>` : '';
      return `<span class="zl-line-chips">${shown.join('')}${extra}</span>`;
    };
    const humanizeIdent = (s) => s
      .replace(/\b(?:WS|WK|LS|FD|IO|EIB|SQL|DFH|CICS)-([A-Z0-9-]+)\b/g, '$1')
      .replace(/\b([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+)\b/g, (m) => m.split('-').map((w) => w.charAt(0) + w.slice(1).toLowerCase()).join(' '));
    const formatRule = (r) => {
      if (Array.isArray(r)) {
        let text = String(r[0] || '');
        const kind = String(r[1] || '').toLowerCase();
        const line = parseInt(r[2], 10);
        const lineNum = Number.isFinite(line) && line > 0 ? line : 0;
        const origin = r[3];
        const para = r[4] ? String(r[4]) : '';
        const member = r[5] ? String(r[5]) : '';
        if (origin === 'code') {
          text = humanizeIdent(text.replace(/^(?:Checks|Calculates)\s+/i, ''));
        }
        const isCalc = kind === 'calculation';
        const badge = isCalc ? 'CALC' : 'CHECK';
        const locParts = [];
        if (member) locParts.push(member);
        if (para) locParts.push(para);
        if (lineNum) locParts.push('L' + lineNum);
        const targetPath = (member && fileByName.get(member.toUpperCase())) || prog.path;
        return {
          badge,
          badgeCls: isCalc ? 'green' : 'blue',
          text: text || '—',
          loc: locParts.join(' · '),
          line: lineNum || 1,
          hasLine: lineNum > 0,
          targetPath,
          ctx: `Business Rule · ${badge}${para ? ' · ' + para : ''}${lineNum ? ' · L' + lineNum : ''}`,
        };
      }
      if (typeof r === 'string') {
        return { badge: 'RULE', badgeCls: 'muted', text: r, loc: '', line: 1, hasLine: false, targetPath: prog.path, ctx: 'Business Rule' };
      }
      if (r && typeof r === 'object') {
        const kind = String(r.kind || '').toLowerCase();
        const isCalc = kind === 'calculation' || kind === 'calc';
        const badge = kind ? (isCalc ? 'CALC' : 'CHECK') : 'RULE';
        const badgeCls = kind ? (isCalc ? 'green' : 'blue') : 'muted';
        const text = String(r.summary || r.rule || r.text || '');
        const line = parseInt(r.line, 10);
        const lineNum = Number.isFinite(line) && line > 0 ? line : 0;
        const locParts = [];
        if (r.member) locParts.push(String(r.member));
        if (r.paragraph) locParts.push(String(r.paragraph));
        if (lineNum) locParts.push('L' + lineNum);
        const targetPath = (r.member && fileByName.get(String(r.member).toUpperCase())) || prog.path;
        return {
          badge,
          badgeCls,
          text: text || JSON.stringify(r),
          loc: locParts.join(' · '),
          line: lineNum || 1,
          hasLine: lineNum > 0,
          targetPath,
          ctx: `Business Rule · ${badge}${r.paragraph ? ' · ' + r.paragraph : ''}${lineNum ? ' · L' + lineNum : ''}`,
        };
      }
      return { badge: 'RULE', badgeCls: 'muted', text: String(r ?? ''), loc: '', line: 1, hasLine: false, targetPath: prog.path, ctx: 'Business Rule' };
    };

    const rtDetailMeta = progRt
      ? [
          typeof progRt.avgMs === 'number' ? `avg ${progRt.avgMs.toFixed(1)} ms` : '',
          progRt.lastRun ? `last run ${progRt.lastRun}` : '',
        ].filter(Boolean).join(' · ')
      : '';

    const hasAnyDetails = Boolean(
      calls.length
      || copies.length
      || dataRows.length
      || rules.length
      || callers.length
      || includers.length
      || entryPoints.length
      || miniNbSvg
    );

    main.innerHTML = `
      <div class="zl-page">
        <div class="zl-detail-actions">
          <button type="button" class="zl-back-btn" id="zl-prog-back">← ${h(backLabel)}</button>
          <div class="zl-detail-actions-right">
            ${cvEnabled ? `<button type="button" class="zl-back-btn zl-code-btn-primary" id="zl-prog-source" aria-label="View source of ${hk(prog.name)}">${ICONS.code}<span>View source</span></button>` : ''}
            ${cvEnabled && isLiveServer ? `<button type="button" class="zl-back-btn" id="zl-prog-export-spec" aria-label="Export living specification for ${hk(prog.name)}">${ICONS.export_ico}<span>Export Spec</span></button>` : ''}
            <button type="button" class="zl-back-btn" id="zl-prog-neighborhood">Neighborhood</button>
            <button type="button" class="zl-back-btn" id="zl-prog-path">Find Path</button>
            <button type="button" class="zl-back-btn" id="zl-prog-impact">Impact →</button>
            ${inCrud ? '<button type="button" class="zl-back-btn" id="zl-prog-crud">CRUD →</button>' : ''}
            ${SC.exists('f:' + prog.path) ? `<button type="button" class="zl-back-btn" id="zl-prog-map">Open in map →</button>` : ''}
          </div>
        </div>
        <header class="zl-page-hdr">
          <div>
            <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:6px;">
              <h1 class="zl-mono">${h(prog.name)}</h1>
              <span class="zl-badge ${prog.lang === 'COBOL' ? '' : 'blue'}">${h(formatLangLabel(prog.lang))}</span>
              ${dom ? `<button type="button" class="zl-badge zl-rel-domain-badge" id="zl-prog-domain-badge" data-domain-id="${hk(dom.id)}" title="Inspect domain ${hk(dom.label || dom.id)}">${ICONS.domain ? `<span class="zl-rel-badge-ico" aria-hidden="true">${ICONS.domain}</span>` : ''}<span>${h(dom.label || dom.id)}</span></button>` : ''}
              ${hot?.cc ? `<span class="zl-badge peach">CC ${h(hot.cc)}</span>` : ''}
              ${progRt ? runtimeBadgeHtml(progRt) : ''}
            </div>
            <p>${h(prog.desc)}</p>
            <p class="zl-mono" style="font-size:12px;color:var(--frappe-subtext0);margin-top:4px;">${cvEnabled ? `<button type="button" class="zl-path-btn" id="zl-prog-path-btn" title="View source of ${hk(prog.path)}">${h(prog.path)}</button>` : h(prog.path)} · ${prog.loc.toLocaleString()} LOC${rtDetailMeta ? ` · ${h(rtDetailMeta)}` : ''}</p>
          </div>
        </header>

        ${entryPoints.length ? `
          <div class="zl-detail-sec zl-rel-section" id="zl-prog-entries">
            <h2>Entry Points Reaching This Member (${entryPoints.length})</h2>
            <div class="zl-rel-chip-strip">
              ${entryPoints.map((ep, idx) => {
                const epKind = String(ep.kind || 'transaction').toLowerCase();
                const kindTag = epKind === 'batch' ? 'BATCH' : epKind === 'screen' ? 'SCREEN' : 'TRAN';
                const badgeCls = epKind === 'batch' ? 'peach' : epKind === 'screen' ? 'green' : 'blue';
                const hops = Number(ep.hops || 0);
                const hopTxt = hops > 0 ? ` · ${hops} ${hops === 1 ? 'hop' : 'hops'}` : '';
                const epLabel = ep.label || ep.id || '';
                const tip = ep.desc ? `${kindTag} ${epLabel} — ${ep.desc}` : `${kindTag} ${epLabel}${hopTxt}`;
                return `<button type="button" class="zl-rel-chip zl-prog-entry-chip" data-prog-entry="${idx}" data-entry-kind="${hk(epKind)}" title="${hk(tip)}"><span class="zl-badge ${badgeCls}">${h(kindTag)}</span><span class="zl-mono">${h(epLabel)}${h(hopTxt)}</span></button>`;
              }).join('')}
            </div>
          </div>
        ` : ''}

        ${miniNbSvg ? `
          <div class="zl-detail-sec zl-rel-section" id="zl-prog-mini-nb">
            <div class="zl-rel-sec-hdr">
              <h2>Relationships at a Glance (1 hop)</h2>
              <button type="button" class="zl-back-btn zl-rel-mini-btn" id="zl-prog-mini-nb-expand">Explore 2 hops →</button>
            </div>
            <div class="zl-nb-wrap zl-nb-compact">${miniNbSvg}</div>
          </div>
        ` : ''}

        ${callers.length ? `
          <div class="zl-detail-sec" id="zl-prog-callers">
            <h2>Called By (${callers.length})</h2>
            <div class="zl-table-scroll zl-table-compact">
              <div class="zl-table-body">
                ${callers.map((c) => {
                  const cPath = c.path || (c.ref ? String(c.ref).replace(/^f:/, '') : '');
                  const cFile = fileByPath.get(cPath);
                  const cName = c.name || cFile?.name || cPath.split('/').pop() || '';
                  const via = c.via || 'CALL';
                  const rawLines = Array.isArray(c.lines) ? c.lines : [];
                  const exists = Boolean(cPath && cFile);
                  const codeBtn = cvEnabled && exists
                    ? `<button type="button" class="zl-inline-code-btn" data-prog-target-code="${hk(cPath)}" data-prog-target-label="${hk(cName)}" title="View source of ${hk(cPath)}" aria-label="View source of ${hk(cName)}">${ICONS.code}</button>`
                    : '';
                  return `<div class="zl-row ${exists ? 'zl-prog-caller' : 'zl-row-static'}" ${exists ? `tabindex="0" role="button" data-target="${hk(cPath)}"` : ''}>
                    <div class="zl-col-4 zl-mono zl-cell-title zl-trunc" title="${hk(cPath)}">${h(cName)}</div>
                    <div class="zl-col-3"><span class="zl-badge blue">${h(via)}</span></div>
                    <div class="zl-col-3 zl-mono zl-cell-muted">${lineChipsHtml(rawLines, cPath || prog.path, `${via} ${prog.name}`)}</div>
                    <div class="zl-col-2 zl-right zl-mono zl-cell-muted"${codeBtn ? ' style="display:flex;align-items:center;justify-content:flex-end;gap:6px;"' : ''}>${codeBtn}<span>${exists ? 'Inspect →' : 'External'}</span></div>
                  </div>`;
                }).join('')}
              </div>
            </div>
          </div>
        ` : ''}

        ${includers.length ? `
          <div class="zl-detail-sec" id="zl-prog-includers">
            <h2>Included By (${includers.length})</h2>
            <div class="zl-table-scroll zl-table-compact">
              <div class="zl-table-body">
                ${includers.map((inc) => {
                  const iPath = inc.path || (inc.ref ? String(inc.ref).replace(/^f:/, '') : '');
                  const iFile = fileByPath.get(iPath);
                  const iName = inc.name || iFile?.name || iPath.split('/').pop() || '';
                  const via = inc.via || 'COPY';
                  const rawLines = Array.isArray(inc.lines) ? inc.lines : [];
                  const exists = Boolean(iPath && iFile);
                  const codeBtn = cvEnabled && exists
                    ? `<button type="button" class="zl-inline-code-btn" data-prog-target-code="${hk(iPath)}" data-prog-target-label="${hk(iName)}" title="View source of ${hk(iPath)}" aria-label="View source of ${hk(iName)}">${ICONS.code}</button>`
                    : '';
                  return `<div class="zl-row ${exists ? 'zl-prog-includer' : 'zl-row-static'}" ${exists ? `tabindex="0" role="button" data-target="${hk(iPath)}"` : ''}>
                    <div class="zl-col-4 zl-mono zl-cell-title zl-trunc" title="${hk(iPath)}">${h(iName)}</div>
                    <div class="zl-col-3"><span class="zl-badge blue">${h(via)}</span></div>
                    <div class="zl-col-3 zl-mono zl-cell-muted">${lineChipsHtml(rawLines, iPath || prog.path, `${via} ${prog.name}`)}</div>
                    <div class="zl-col-2 zl-right zl-mono zl-cell-muted"${codeBtn ? ' style="display:flex;align-items:center;justify-content:flex-end;gap:6px;"' : ''}>${codeBtn}<span>${exists ? 'Inspect →' : 'External'}</span></div>
                  </div>`;
                }).join('')}
              </div>
            </div>
          </div>
        ` : ''}

        ${calls.length ? `
          <div class="zl-detail-sec">
            <h2>Calls (${calls.length})</h2>
            <div class="zl-table-scroll zl-table-compact">
              <div class="zl-table-body">
                ${calls.map((c) => {
                  const name = Array.isArray(c) ? c[0] : (c.name || c.target || '');
                  const rawLines = Array.isArray(c) ? c[1] : [];
                  const target = Array.isArray(c) ? (c[2] || '') : '';
                  const via = Array.isArray(c) ? (c[3] || '') : '';
                  const exists = !!(target && fileByPath.has(target));
                  const codeBtn = cvEnabled && exists
                    ? `<button type="button" class="zl-inline-code-btn" data-prog-target-code="${hk(target)}" data-prog-target-label="${hk(name)}" title="View source of ${hk(target)}" aria-label="View source of ${hk(name)}">${ICONS.code}</button>`
                    : '';
                  return `<div class="zl-row ${exists ? 'zl-prog-call' : 'zl-row-static'}" ${exists ? `tabindex="0" role="button" data-target="${hk(target)}"` : ''}>
                    <div class="zl-col-4 zl-mono zl-cell-title">${h(name)}</div>
                    <div class="zl-col-3">${via ? `<span class="zl-badge blue">${h(via)}</span>` : '<span class="zl-badge muted">CALL</span>'}</div>
                    <div class="zl-col-3 zl-mono zl-cell-muted">${lineChipsHtml(rawLines, prog.path, `${via || 'CALL'} ${name}`)}</div>
                    <div class="zl-col-2 zl-right zl-mono zl-cell-muted"${codeBtn ? ' style="display:flex;align-items:center;justify-content:flex-end;gap:6px;"' : ''}>${codeBtn}<span>${exists ? 'Inspect →' : 'External'}</span></div>
                  </div>`;
                }).join('')}
              </div>
            </div>
          </div>
        ` : ''}

        ${copies.length ? `
          <div class="zl-detail-sec">
            <h2>Copybooks (${copies.length})</h2>
            <div class="zl-table-scroll zl-table-compact">
              <div class="zl-table-body">
                ${copies.map((c) => {
                  const name = Array.isArray(c) ? c[0] : (c.name || '');
                  const rawLines = Array.isArray(c) ? c[1] : [];
                  const target = Array.isArray(c) ? (c[2] || '') : '';
                  const exists = !!(target && fileByPath.has(target));
                  const codeBtn = cvEnabled && exists
                    ? `<button type="button" class="zl-inline-code-btn" data-prog-target-code="${hk(target)}" data-prog-target-label="${hk(name)}" title="View source of ${hk(target)}" aria-label="View source of ${hk(name)}">${ICONS.code}</button>`
                    : '';
                  return `<div class="zl-row ${exists ? 'zl-prog-call' : 'zl-row-static'}" ${exists ? `tabindex="0" role="button" data-target="${hk(target)}"` : ''}>
                    <div class="zl-col-4 zl-mono zl-cell-title">${h(name)}</div>
                    <div class="zl-col-3"><span class="zl-badge blue">Copybook</span></div>
                    <div class="zl-col-3 zl-mono zl-cell-muted">${lineChipsHtml(rawLines, prog.path, `COPY ${name}`)}</div>
                    <div class="zl-col-2 zl-right zl-mono zl-cell-muted"${codeBtn ? ' style="display:flex;align-items:center;justify-content:flex-end;gap:6px;"' : ''}>${codeBtn}<span>${exists ? 'Inspect →' : 'IBM / External'}</span></div>
                  </div>`;
                }).join('')}
              </div>
            </div>
          </div>
        ` : ''}

        ${dataRows.length ? `
          <div class="zl-detail-sec">
            <h2>Data Accessed (${dataRows.length})</h2>
            <div class="zl-table-scroll zl-table-compact">
              <div class="zl-table-body">
                ${dataRows.map((d, idx) => {
                  const { name, kind, access, rawLines, hasLines, resItem } = d;
                  const findBtn = cvEnabled && !hasLines && name
                    ? `<button type="button" class="zl-inline-code-btn" data-prog-query="${hk(name)}" data-prog-query-ctx="${hk(`${name} · ${access || kind}`)}" title="Find ${hk(name)} in ${hk(prog.path)}" aria-label="Find ${hk(name)} in source">${ICONS.code}</button>`
                    : '';
                  const lineageBtn = name
                    ? `<button type="button" class="zl-back-btn zl-rel-mini-btn" data-prog-data-lineage="${hk(name)}" title="Open data lineage for ${hk(name)}">Lineage</button>`
                    : '';
                  const rightMeta = hasLines
                    ? lineChipsHtml(rawLines, prog.path, `${name} · ${access || kind}`)
                    : (kind ? `<span>${h(kind)}</span>${findBtn}` : findBtn);
                  return `<div class="zl-row ${resItem ? 'zl-prog-data-link' : 'zl-row-static'}" ${resItem ? `tabindex="0" role="button" data-prog-data-idx="${idx}" title="Inspect resource ${hk(resItem.name)}"` : ''}>
                    <div class="zl-col-4 zl-mono zl-cell-title zl-trunc" title="${hk(name)}">${h(name)}</div>
                    <div class="zl-col-3"><span class="zl-badge ${String(access || '').includes('write') ? 'peach' : 'green'}">${h(access || kind)}</span></div>
                    <div class="zl-col-5 zl-right zl-mono zl-cell-muted" style="display:flex;align-items:center;justify-content:flex-end;gap:6px;flex-wrap:wrap;">${rightMeta}${lineageBtn}${resItem ? '<span>Inspect →</span>' : ''}</div>
                  </div>`;
                }).join('')}
              </div>
            </div>
          </div>
        ` : ''}

        ${rules.length ? `
          <div class="zl-detail-sec">
            <h2>Extracted Business Rules (${rules.length})</h2>
            <div class="zl-table-body">
              ${rules.slice(0, 20).map((r) => {
                const it = formatRule(r);
                if (!cvEnabled) {
                  return `
                <div class="zl-row zl-row-static zl-rule-row">
                  <div class="zl-col-2"><span class="zl-badge ${it.badgeCls}">${h(it.badge)}</span></div>
                  <div class="${it.loc ? 'zl-col-7' : 'zl-col-10'} zl-cell-title" style="font-weight:400;line-height:1.45;overflow-wrap:anywhere;">${h(it.text)}</div>
                  ${it.loc ? `<div class="zl-col-3 zl-right zl-mono zl-cell-muted zl-trunc" title="${hk(it.loc)}">${h(it.loc)}</div>` : ''}
                </div>
              `;
                }
                return `
                <div class="zl-row zl-rule-row zl-rule-jump" tabindex="0" role="button" data-rule-path="${hk(it.targetPath)}" data-rule-line="${it.line}" data-rule-ctx="${hk(it.ctx)}" title="View source at ${hk(it.targetPath)}:${it.line}">
                  <div class="zl-col-2"><span class="zl-badge ${it.badgeCls}">${h(it.badge)}</span></div>
                  <div class="${it.loc ? 'zl-col-7' : 'zl-col-10'} zl-cell-title" style="font-weight:400;line-height:1.45;overflow-wrap:anywhere;">${h(it.text)}</div>
                  ${it.loc ? `<div class="zl-col-3 zl-right zl-mono zl-cell-muted zl-trunc" title="${hk(it.loc)}"><span class="zl-line-chip">${h(it.loc)}</span></div>` : ''}
                </div>
              `;
              }).join('')}
            </div>
          </div>
        ` : ''}

        ${!hasAnyDetails ? '<div class="zl-empty">No call, copybook, data, relationship, or business rule details recorded for this member.</div>' : ''}
      </div>
    `;

    const backToProg = () => renderProgramDetail(prog, returnFn, backLabel);
    const backToProgLabel = `Back to ${prog.name}`;

    document.getElementById('zl-prog-back').addEventListener('click', () => (returnFn || renderPrograms)());
    document.getElementById('zl-prog-source')?.addEventListener('click', (ev) => openCode(prog.path, { label: prog.name, triggerEl: ev.currentTarget }));
    document.getElementById('zl-prog-export-spec')?.addEventListener('click', (ev) => openSpecModal(prog, ev.currentTarget));
    document.getElementById('zl-prog-neighborhood')?.addEventListener('click', () => window.ZL_OPEN_NEIGHBORHOOD?.('f:' + prog.path));
    document.getElementById('zl-prog-path')?.addEventListener('click', () => window.ZL_OPEN_CONNECTIONS?.('f:' + prog.path));
    document.getElementById('zl-prog-path-btn')?.addEventListener('click', (ev) => openCode(prog.path, { label: prog.name, triggerEl: ev.currentTarget }));
    document.getElementById('zl-prog-impact')?.addEventListener('click', () => window.ZL_OPEN_IMPACT?.('f:' + prog.path));
    document.getElementById('zl-prog-crud')?.addEventListener('click', () => window.ZL_OPEN_CRUD?.(prog.name));
    document.getElementById('zl-prog-map')?.addEventListener('click', () => openInMap('f:' + prog.path));
    document.getElementById('zl-prog-mini-nb-expand')?.addEventListener('click', () => window.ZL_OPEN_NEIGHBORHOOD?.('f:' + prog.path));
    if (dom) {
      document.getElementById('zl-prog-domain-badge')?.addEventListener('click', () => {
        if (typeof S.renderDomainDetail === 'function') {
          S.renderDomainDetail(dom.id, backToProg, backToProgLabel);
        } else {
          openInMap('n:' + dom.id);
        }
      });
    }
    main.querySelectorAll('[data-prog-entry]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const ep = entryPoints[+btn.dataset.progEntry];
        if (!ep) return;
        const epKind = String(ep.kind || '').toLowerCase();
        if (epKind === 'batch') {
          if (typeof S.renderBatchDetail === 'function') {
            S.renderBatchDetail(ep.flow?.id || String(ep.id || '').replace(/^flow:/, '') || ep.label, backToProg, backToProgLabel);
            return;
          }
          if (ep.flow?.id && typeof S.playInMap === 'function') {
            S.playInMap(ep.flow.id);
            return;
          }
          if (ep.file) openInMap('f:' + ep.file);
          return;
        }
        if (epKind === 'screen') {
          const scr = ep.screen;
          if (scr?.bms_maps?.length && typeof S.renderScreenDetail === 'function') {
            const scrItem = {
              id: scr.id || scr.file || ep.id,
              name: scr.name || scr.url || ep.label,
              entry: scr.url || '—',
              prog: (scr.file || '').split('/').pop().replace(/\.[^.]+$/, ''),
              file: scr.file || '',
              desc: scr.description || '',
              tags: scr.tags || [],
              raw: scr,
            };
            S.renderScreenDetail(scrItem, [scrItem], backToProg);
            return;
          }
          if (scr && typeof S.showScreenBehind === 'function') {
            S.showScreenBehind(scr);
            return;
          }
          if (ep.file) openInMap('f:' + ep.file);
          return;
        }
        if (typeof S.renderTransactionDetail === 'function') {
          S.renderTransactionDetail(ep.label || ep.route?.p || String(ep.id || '').replace(/^tran:/, ''), backToProg, backToProgLabel);
          return;
        }
        if (ep.file) openInMap('f:' + ep.file);
        else if (ep.id) openInMap(ep.id);
      });
    });
    if (miniNbSvg && miniNb) {
      const nbEntityById = new Map();
      for (const item of [...(miniNb.upstream || []), ...(miniNb.downstream || [])]) {
        if (item?.entity?.id) nbEntityById.set(item.entity.id, item.entity);
      }
      const miniNbWrap = document.getElementById('zl-prog-mini-nb');
      if (miniNbWrap) {
        bindRowActivation(miniNbWrap, '[data-nb-id]', (el) => {
          const nbId = el.getAttribute('data-nb-id') || el.dataset?.nbId || '';
          if (!nbId || nbId === 'f:' + prog.path) return;
          const entity = nbEntityById.get(nbId) || null;
          if (nbId.startsWith('f:') || entity?.path) {
            const targetPath = entity?.path || nbId.slice(2);
            const f = fileByPath.get(targetPath);
            if (f) {
              renderProgramDetail(progFromFile(f), backToProg, backToProgLabel);
              return;
            }
          }
          const resItem = entity?.resourceItem
            || resolveResourceItem(nbId, entity?.kind || '', resCatalog)
            || (entity?.label ? resolveResourceItem(entity.label, entity.kind || '', resCatalog) : null);
          if (resItem && typeof S.renderResourceDetail === 'function') {
            S.renderResourceDetail(resItem, backToProg, backToProgLabel);
            return;
          }
          if (nbId.startsWith('n:area.') || entity?.domainId) {
            const domId = entity?.domainId || nbId.replace(/^n:/, '');
            if (typeof S.renderDomainDetail === 'function') {
              S.renderDomainDetail(domId, backToProg, backToProgLabel);
            } else {
              openInMap('n:' + domId);
            }
            return;
          }
          if (nbId.startsWith('flow:') || entity?.flowId) {
            const fid = entity?.flowId || nbId.slice(5);
            if (typeof S.renderBatchDetail === 'function') {
              S.renderBatchDetail(fid, backToProg, backToProgLabel);
              return;
            }
          }
          if (nbId.startsWith('tran:')) {
            const code = entity?.label || nbId.slice(5);
            if (typeof S.renderTransactionDetail === 'function') {
              S.renderTransactionDetail(code, backToProg, backToProgLabel);
              return;
            }
          }
          if (SC.exists?.(nbId)) openInMap(nbId);
          else window.ZL_OPEN_NEIGHBORHOOD?.(nbId);
        });
      }
    }
    main.querySelectorAll('[data-prog-line]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        const targetPath = btn.dataset.progLinePath || prog.path;
        const targetFile = fileByPath.get(targetPath);
        openCode(targetPath, {
          line: +btn.dataset.progLine || 1,
          label: targetFile?.name || prog.name,
          context: btn.dataset.progLineCtx || '',
          triggerEl: btn,
        });
      });
    });
    main.querySelectorAll('[data-prog-query]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        openCode(prog.path, {
          query: btn.dataset.progQuery || '',
          label: prog.name,
          context: btn.dataset.progQueryCtx || '',
          triggerEl: btn,
        });
      });
    });
    main.querySelectorAll('[data-prog-data-lineage]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        const storeName = btn.dataset.progDataLineage || '';
        if (storeName) window.ZL_OPEN_LINEAGE?.(storeName);
      });
    });
    main.querySelectorAll('[data-prog-target-code]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        openCode(btn.dataset.progTargetCode, { label: btn.dataset.progTargetLabel || '', triggerEl: btn });
      });
    });
    bindRowActivation(main, '.zl-rule-jump', (el) => {
      openCode(el.dataset.rulePath || prog.path, {
        line: +el.dataset.ruleLine || 1,
        context: el.dataset.ruleCtx || 'Business Rule',
        triggerEl: el,
      });
    });
    bindRowActivation(main, '.zl-prog-data-link', (el) => {
      const idx = +el.dataset.progDataIdx;
      const row = dataRows[idx];
      if (!row?.resItem) return;
      if (typeof S.renderResourceDetail === 'function') {
        S.renderResourceDetail(row.resItem, backToProg, backToProgLabel);
      } else if (row.resItem.id && SC.exists(row.resItem.id)) {
        openInMap(row.resItem.id);
      }
    });
    bindRowActivation(main, '.zl-prog-caller[data-target], .zl-prog-includer[data-target], .zl-prog-call[data-target]', (el) => {
      const t = el.dataset.target;
      const f = fileByPath.get(t);
      if (!f) return;
      renderProgramDetail(progFromFile(f), backToProg, backToProgLabel);
    });
  }

  function renderPrograms() {
    const main = S.main;
    if (!main) return;
    const rtRoot = (S.G || G || {}).runtime;
    const hasRuntime = Boolean(rtRoot && rtRoot.hasStats);
    const langOf = (f) => {
      const k = (f.l || f.k || f.lang || '').toUpperCase();
      if (f.kind === 'copybook' || k === 'COPYBOOK' || /\.(cpy|copy)$/i.test(f.p || '')) return 'COPYBOOK';
      if (k === 'BMS' || /\.bms$/i.test(f.p || '')) return 'BMS';
      if (k === 'COBOL' || /\.(cbl|cob)$/i.test(f.p || '')) return 'COBOL';
      if (k === 'ASM' || k === 'HLASM' || /\.(asm|s)$/i.test(f.p || '')) return 'ASM';
      if (k === 'REXX' || /\.rexx?$/i.test(f.p || '')) return 'REXX';
      if (k === 'PLI' || k === 'PL/I' || /\.(pli|pl1)$/i.test(f.p || '')) return 'PL/I';
      if (k === 'JCL' || /\.(jcl|proc)$/i.test(f.p || '')) return 'JCL';
      return k || 'OTHER';
    };
    // Deduplicate outgoing call edges (l.k === 'call') against code.calls
    const callTargetsByFile = new Map();
    const normTarget = (raw) => {
      const s = String(raw || '').replace(/^f:/, '').split('/').pop().replace(/\.[^.]+$/, '');
      return s.toUpperCase();
    };
    for (const l of links) {
      if (l.k === 'call' && l.a && l.b) {
        if (!callTargetsByFile.has(l.a)) callTargetsByFile.set(l.a, new Set());
        if (Array.isArray(l.names) && l.names.length) {
          for (const nm of l.names) callTargetsByFile.get(l.a).add(normTarget(nm));
        } else {
          callTargetsByFile.get(l.a).add(normTarget(l.b));
        }
      }
    }
    const rows = files.map((f) => {
      const lang = langOf(f);
      const code = codeMap[f.p] || {};
      const callSet = new Set(callTargetsByFile.get('f:' + f.p) || []);
      for (const c of code.calls || []) {
        const nm = Array.isArray(c) ? c[0] : (typeof c === 'object' && c ? (c.name || c.target) : c);
        if (nm) callSet.add(normTarget(nm));
      }
      const rt = hasRuntime ? runtimeOf(f) : null;
      return {
        path: f.p,
        name: f.name || (f.p || '').split('/').pop(),
        lang,
        desc: f.d || `${formatLangLabel(lang)} member`,
        loc: f.loc || 0,
        calls: callSet.size,
        runtime: rt,
        rtTier: runtimeTierOf(rt),
      };
    });
    const counts = new Map([['ALL', rows.length]]);
    for (const r of rows) counts.set(r.lang, (counts.get(r.lang) || 0) + 1);
    const langs = ['ALL', ...[...counts.keys()].filter((k) => k !== 'ALL')];

    let { activeLang, activeRuntime, query, page, sortKey, sortDir } = progState;
    if (!langs.includes(activeLang)) { activeLang = 'ALL'; progState.activeLang = 'ALL'; }
    if (!hasRuntime) { activeRuntime = 'ALL'; progState.activeRuntime = 'ALL'; }

    const hotCount = hasRuntime ? rows.filter((r) => r.rtTier === 'hot').length : 0;
    const deadCount = hasRuntime ? rows.filter((r) => r.rtTier === 'dead').length : 0;
    const langColCls = hasRuntime ? 'zl-col-3' : 'zl-col-2';
    const descColCls = hasRuntime ? 'zl-col-3' : 'zl-col-4';
    const rtFilterBarHtml = hasRuntime ? `
        <div class="zl-filter-bar zl-rt-filter-bar" id="zl-prog-rt-pills" role="group" aria-label="Production activity filter">
          <span class="zl-rt-filter-lbl">Activity:</span>
          <button type="button" class="zl-filter-pill ${activeRuntime === 'ALL' ? 'active' : ''}" aria-pressed="${activeRuntime === 'ALL' ? 'true' : 'false'}" data-rt="ALL" data-runtime-filter="all">All (${rows.length})</button>
          <button type="button" class="zl-filter-pill ${activeRuntime === 'HOT' ? 'active' : ''}" aria-pressed="${activeRuntime === 'HOT' ? 'true' : 'false'}" data-rt="HOT" data-runtime-filter="hot">High traffic (${hotCount})</button>
          <button type="button" class="zl-filter-pill ${activeRuntime === 'DEAD' ? 'active' : ''}" aria-pressed="${activeRuntime === 'DEAD' ? 'true' : 'false'}" data-rt="DEAD" data-runtime-filter="dead">Unused (${deadCount})</button>
        </div>
    ` : '';

    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Programs</h1>
            <p>COBOL, JCL, ASM, REXX, PL/I, BMS and Copybooks</p>
          </div>
          ${searchBoxHtml('zl-prog-search', 'Search program, path, or summary...')}
        </header>
        <div class="zl-filter-bar" id="zl-prog-pills">
          ${langs.map((l) => `<button type="button" class="zl-filter-pill ${l === activeLang ? 'active' : ''}" aria-pressed="${l === activeLang ? 'true' : 'false'}" data-lang="${hk(l)}">${h(formatLangLabel(l, true))} (${counts.get(l)})</button>`).join('')}
        </div>
        ${rtFilterBarHtml}
        <div class="zl-table-scroll">
          <div class="zl-table-hdr">
            <button type="button" class="zl-sort-btn zl-col-2" data-sort="name" aria-sort="none"><span>Program</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn ${langColCls}" data-sort="lang" aria-sort="none"><span>Language</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn ${descColCls}" data-sort="desc" aria-sort="none"><span>Description</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-1 right" data-sort="loc" aria-sort="none"><span>LOC</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-1 right" data-sort="calls" aria-sort="none"><span>Calls</span>${ICONS.sort}</button>
            <div class="zl-col-2 zl-right">Action</div>
          </div>
          <div class="zl-table-body" id="zl-prog-body"></div>
        </div>
        <div class="zl-empty" id="zl-prog-empty" hidden>No programs match your current filter.</div>
        <div class="zl-pager" id="zl-prog-pager">
          <span id="zl-prog-count"></span>
          <div class="zl-pager-btns" id="zl-prog-pager-btns">
            <button type="button" id="zl-prog-prev">← Prev</button>
            <span id="zl-prog-page"></span>
            <button type="button" id="zl-prog-next">Next →</button>
          </div>
        </div>
      </div>
    `;

    const body = document.getElementById('zl-prog-body');
    const empty = document.getElementById('zl-prog-empty');
    const countEl = document.getElementById('zl-prog-count');
    const pageEl = document.getElementById('zl-prog-page');
    const pagerBtns = document.getElementById('zl-prog-pager-btns');
    const prevBtn = document.getElementById('zl-prog-prev');
    const nextBtn = document.getElementById('zl-prog-next');

    function draw() {
      const q = query.trim().toLowerCase();
      let list = rows.filter((r) => (activeLang === 'ALL' || r.lang === activeLang)
        && (!hasRuntime || activeRuntime === 'ALL'
          || (activeRuntime === 'HOT' && r.rtTier === 'hot')
          || (activeRuntime === 'DEAD' && r.rtTier === 'dead'))
        && (!q || r.name.toLowerCase().includes(q) || r.desc.toLowerCase().includes(q) || r.path.toLowerCase().includes(q)));
      if (sortKey) {
        list = list.slice().sort((a, b) => {
          const cmp = (sortKey === 'loc' || sortKey === 'calls')
            ? a[sortKey] - b[sortKey]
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
        let codeBtn = '';
        if (cvEnabled) {
          codeBtn = r.path
            ? `<button type="button" class="zl-icon-btn" data-prog-code="${i}" title="${hk('View source of ' + r.path)}" aria-label="${hk('View source of ' + r.name)}">${ICONS.code}</button>`
            : `<button type="button" class="zl-icon-btn" disabled title="Source path unavailable" aria-label="Source path unavailable">${ICONS.code}</button>`;
        } else {
          const vsUrl = editorHref(r.path);
          codeBtn = vsUrl
            ? `<a class="zl-icon-btn" href="${hk(vsUrl)}" data-prog-vs="${i}" title="${hk('Open ' + r.path + ' in VS Code')}" aria-label="${hk('Open ' + r.path + ' in VS Code')}">${ICONS.code}</a>`
            : `<button type="button" class="zl-icon-btn" disabled title="Source path unavailable" aria-label="Source path unavailable">${ICONS.code}</button>`;
        }
        const hasMap = SC.exists('f:' + r.path);
        const mapBtn = hasMap
          ? `<button type="button" class="zl-icon-btn" data-prog-map="${i}" title="View in map" aria-label="View in map">${ICONS.map}</button>`
          : `<button type="button" class="zl-icon-btn" disabled title="Not on map" aria-label="Not on map">${ICONS.map}</button>`;
        const rtHtml = hasRuntime && r.runtime ? runtimeBadgeHtml(r.runtime) : '';
        return `
        <div class="zl-row" tabindex="0" role="button" data-pidx="${i}" data-path="${hk(r.path)}" title="${hk(r.name)} (${hk(r.path)}) — Click to inspect details">
          <div class="zl-col-2 zl-mono zl-cell-title zl-trunc" title="${hk(r.path)}">${h(r.name)}</div>
          <div class="${langColCls} zl-prog-lang-cell"><span class="zl-badge ${r.lang === 'COBOL' ? '' : r.lang === 'COPYBOOK' || r.lang === 'BMS' ? 'blue' : 'muted'}">${h(formatLangLabel(r.lang))}</span>${rtHtml}</div>
          <div class="${descColCls} zl-cell-muted zl-trunc" title="${hk(r.desc)}">${h(r.desc)}</div>
          <div class="zl-col-1 zl-right zl-mono zl-cell-muted">${r.loc.toLocaleString()}</div>
          <div class="zl-col-1 zl-right zl-mono zl-cell-muted">${r.calls}</div>
          <div class="zl-col-2 zl-right">
            <div class="zl-icon-actions">
              ${mapBtn}
              <button type="button" class="zl-icon-btn" disabled data-prog-test="${i}" title="Coming soon" aria-label="Test (Coming soon)">${ICONS.flask}</button>
              ${codeBtn}
            </div>
          </div>
        </div>
      `;
      }).join('');
      bindRowActivation(body, '.zl-row', (el) => renderProgramDetail(slice[+el.dataset.pidx], renderPrograms));
      body.querySelectorAll('[data-prog-map]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.progMap];
          if (r) openInMap('f:' + r.path);
        });
      });
      body.querySelectorAll('[data-prog-vs]').forEach((lnk) => {
        lnk.addEventListener('click', (ev) => {
          ev.stopPropagation();
        });
      });
      body.querySelectorAll('[data-prog-code]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.progCode];
          if (r && r.path) openCode(r.path, { label: r.name, triggerEl: btn });
        });
      });
      body.querySelectorAll('[data-prog-test]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
        });
      });
      countEl.textContent = total ? `Showing ${start + 1}–${Math.min(start + PAGE_SIZE, total)} of ${total} programs` : '0 programs';
      pageEl.textContent = `Page ${page} of ${pages}`;
      pagerBtns.hidden = pages <= 1;
      prevBtn.disabled = page <= 1;
      nextBtn.disabled = page >= pages;
    }

    const syncProgState = () => Object.assign(progState, { activeLang, activeRuntime, query, page, sortKey, sortDir });
    const progSearchEl = document.getElementById('zl-prog-search');
    if (progSearchEl && query) progSearchEl.value = query;
    bindSearchBox('zl-prog-search', (val) => { query = val; page = 1; syncProgState(); draw(); });
    main.querySelectorAll('#zl-prog-pills .zl-filter-pill').forEach((b) => {
      const isAct = b.dataset.lang === activeLang;
      b.classList.toggle('active', isAct);
      b.setAttribute('aria-pressed', String(isAct));
      b.addEventListener('click', () => {
        activeLang = b.dataset.lang;
        page = 1;
        syncProgState();
        main.querySelectorAll('#zl-prog-pills .zl-filter-pill').forEach((x) => {
          const on = x === b;
          x.classList.toggle('active', on);
          x.setAttribute('aria-pressed', String(on));
        });
        draw();
      });
    });
    if (hasRuntime) {
      main.querySelectorAll('#zl-prog-rt-pills .zl-filter-pill').forEach((b) => {
        const isAct = b.dataset.rt === activeRuntime;
        b.classList.toggle('active', isAct);
        b.setAttribute('aria-pressed', String(isAct));
        b.addEventListener('click', () => {
          activeRuntime = b.dataset.rt;
          page = 1;
          syncProgState();
          main.querySelectorAll('#zl-prog-rt-pills .zl-filter-pill').forEach((x) => {
            const on = x === b;
            x.classList.toggle('active', on);
            x.setAttribute('aria-pressed', String(on));
          });
          draw();
        });
      });
    }
    main.querySelectorAll('.zl-sort-btn').forEach((b) => {
      b.addEventListener('click', () => {
        const k = b.dataset.sort;
        sortDir = sortKey === k && sortDir === 'asc' ? 'desc' : 'asc';
        sortKey = k;
        page = 1;
        syncProgState();
        draw();
      });
    });
    prevBtn.addEventListener('click', () => { if (page > 1) { page--; syncProgState(); draw(); } });
    nextBtn.addEventListener('click', () => { page++; syncProgState(); draw(); });
    draw();
  }

  S.renderProgramDetail = renderProgramDetail;
  S.registerView('programs', renderPrograms);
})();
