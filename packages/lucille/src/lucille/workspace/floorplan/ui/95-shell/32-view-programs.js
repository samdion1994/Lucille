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

  function langOf(f) {
    const k = (f.l || f.k || f.lang || '').toUpperCase();
    if (f.kind === 'copybook' || k === 'COPYBOOK' || /\.(cpy|copy)$/i.test(f.p || '')) return 'COPYBOOK';
    if (k === 'BMS' || /\.bms$/i.test(f.p || '')) return 'BMS';
    if (k === 'COBOL' || /\.(cbl|cob)$/i.test(f.p || '')) return 'COBOL';
    if (k === 'ASM' || k === 'HLASM' || /\.(asm|s)$/i.test(f.p || '')) return 'ASM';
    if (k === 'REXX' || /\.rexx?$/i.test(f.p || '')) return 'REXX';
    if (k === 'PLI' || k === 'PL/I' || /\.(pli|pl1)$/i.test(f.p || '')) return 'PL/I';
    if (k === 'JCL' || /\.(jcl|proc)$/i.test(f.p || '')) return 'JCL';
    return k || 'OTHER';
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
      const clickHandler = it && it.onClick;
      if (typeof clickHandler === 'function' && idx < items.length - 1) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'zl-crumb-btn';
        btn.textContent = it.label;
        btn.addEventListener('click', clickHandler);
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

  function findProgByParam(param) {
    const raw = String(param || '').trim();
    if (!raw) return null;
    const clean = raw.replace(/^f:/, '');
    const f = files.find((x) => x.p === clean)
      || files.find((x) => String(x.name || '').toUpperCase() === clean.toUpperCase());
    if (!f) return null;
    const lang = langOf(f);
    return {
      path: f.p,
      name: f.name || (f.p || '').split('/').pop(),
      lang,
      desc: f.d || `${formatLangLabel(lang)} member`,
      loc: f.loc || 0,
    };
  }

  function renderProgramDetail(prog, returnFn, backLabel = 'Back to Programs', opts = {}) {
    const main = S.main;
    if (!main) return;
    const detailOpts = (opts && typeof opts === 'object') ? opts : {};
    const trail = Array.isArray(detailOpts.trail) ? detailOpts.trail : [];
    const isProgramsList = !returnFn || returnFn === renderPrograms || returnFn === S.views.programs;
    const goBack = () => {
      if (isProgramsList && typeof S.clearDetailRoute === 'function') {
        S.clearDetailRoute('programs');
      } else {
        (returnFn || renderPrograms)();
      }
    };
    if (isProgramsList || S.getCurrentView?.() === 'programs') {
      S.setDetailRoute?.('programs', prog.path, {
        key: `file:${prog.path}`,
        skipPush: Boolean(detailOpts.skipPush),
        replace: Boolean(detailOpts.replace),
        fromHash: Boolean(detailOpts.fromHash),
        onBack: isProgramsList ? null : goBack,
        label: prog.name,
        kind: 'Program',
        sub: prog.path,
        view: 'programs',
        detail: prog.path,
        codePath: prog.path,
        run: () => {
          S.setView?.('programs', { skipRender: true, skipPush: true });
          renderProgramDetail(prog, renderPrograms);
        },
      });
    }
    main.scrollTop = 0;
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

    main.innerHTML = `
      <div class="zl-page">
        <div class="zl-detail-topbar">
          <div class="zl-detail-topbar-left">
            <button type="button" class="zl-back-btn" id="zl-prog-back" aria-label="${hk(backLabel)}" title="${hk(backLabel)}">←</button>
            <div id="zl-prog-crumb"></div>
          </div>
          <div class="zl-detail-actions-right"></div>
        </div>
        <header class="zl-page-hdr zl-detail-hdr">
          <div class="zl-detail-hdr-main">
            <div class="zl-detail-title-row">
              <h1 class="zl-mono">${h(prog.name)}</h1>
              <span class="zl-badge ${prog.lang === 'COBOL' ? '' : 'blue'}" title="${hk(formatLangLabel(prog.lang))}">${h(formatLangLabel(prog.lang))}</span>
              ${hot?.cc ? `<span class="zl-badge peach">CC ${h(hot.cc)}</span>` : ''}
              ${progRt ? runtimeBadgeHtml(progRt) : ''}
            </div>
            <p>${h(prog.desc)}</p>
            <p class="zl-mono zl-detail-meta">${cvEnabled ? `<button type="button" class="zl-path-btn" id="zl-prog-path-btn" title="View source of ${hk(prog.path)}">${h(prog.path)}</button>` : h(prog.path)} · ${prog.loc.toLocaleString()} LOC${rtDetailMeta ? ` · ${h(rtDetailMeta)}` : ''}</p>
            <div class="zl-detail-actions">
              ${cvEnabled ? `<button type="button" class="zl-btn zl-btn-primary zl-code-btn-primary" id="zl-prog-source" aria-label="View source of ${hk(prog.name)}">${ICONS.code}<span>View source</span></button>` : ''}
              ${cvEnabled && isLiveServer ? `<button type="button" class="zl-btn zl-btn-ghost" id="zl-prog-export-spec" aria-label="Export living specification for ${hk(prog.name)}">${ICONS.export_ico}<span>Export Spec</span></button>` : ''}
              <button type="button" class="zl-btn zl-btn-ghost" id="zl-prog-impact" title="Analyze change impact for ${hk(prog.name)}">Impact →</button>
              ${inCrud ? `<button type="button" class="zl-btn zl-btn-ghost" id="zl-prog-crud" title="Open CRUD matrix for ${hk(prog.name)}">CRUD →</button>` : ''}
              ${SC.exists('f:' + prog.path) ? `<button type="button" class="zl-btn zl-btn-ghost" id="zl-prog-map" title="Open ${hk(prog.name)} in interactive map">Map →</button>` : ''}
            </div>
          </div>
        </header>

        ${calls.length ? `
          <div class="zl-detail-sec">
            <h2>Calls (${calls.length})</h2>
            <div class="zl-table-scroll zl-table-compact zl-detail-list">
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
                    <div class="zl-col-4 zl-mono zl-cell-title zl-trunc" title="${hk(name)}">${h(name)}</div>
                    <div class="zl-col-3">${via ? `<span class="zl-badge blue" title="${hk(via)}">${h(via)}</span>` : '<span class="zl-badge muted" title="CALL">CALL</span>'}</div>
                    <div class="zl-col-2 zl-mono zl-cell-muted">${lineChipsHtml(rawLines, prog.path, `${via || 'CALL'} ${name}`)}</div>
                    <div class="zl-col-3 zl-right zl-mono zl-cell-muted zl-detail-row-act">${codeBtn}<span>${exists ? 'Inspect →' : 'External'}</span></div>
                  </div>`;
                }).join('')}
              </div>
            </div>
          </div>
        ` : ''}

        ${copies.length ? `
          <div class="zl-detail-sec">
            <h2>Copybooks (${copies.length})</h2>
            <div class="zl-table-scroll zl-table-compact zl-detail-list">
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
                    <div class="zl-col-4 zl-mono zl-cell-title zl-trunc" title="${hk(name)}">${h(name)}</div>
                    <div class="zl-col-3"><span class="zl-badge blue" title="Copybook">Copybook</span></div>
                    <div class="zl-col-2 zl-mono zl-cell-muted">${lineChipsHtml(rawLines, prog.path, `COPY ${name}`)}</div>
                    <div class="zl-col-3 zl-right zl-mono zl-cell-muted zl-detail-row-act">${codeBtn}<span>${exists ? 'Inspect →' : 'External'}</span></div>
                  </div>`;
                }).join('')}
              </div>
            </div>
          </div>
        ` : ''}

        ${dataRefs.length ? `
          <div class="zl-detail-sec">
            <h2>Data Accessed (${dataRefs.length})</h2>
            <div class="zl-table-scroll zl-table-compact zl-detail-list">
              <div class="zl-table-body">
                ${dataRefs.map((d) => {
                  const name = Array.isArray(d) ? d[0] : (d.name || '');
                  const kind = Array.isArray(d) ? d[1] : '';
                  const access = Array.isArray(d) ? d[2] : '';
                  const rawLines = Array.isArray(d) ? d[3] : [];
                  const hasLines = Array.isArray(rawLines) && rawLines.length > 0;
                  const findBtn = cvEnabled && !hasLines && name
                    ? `<button type="button" class="zl-inline-code-btn" data-prog-query="${hk(name)}" data-prog-query-ctx="${hk(`${name} · ${access || kind}`)}" title="Find ${hk(name)} in ${hk(prog.path)}" aria-label="Find ${hk(name)} in source">${ICONS.code}</button>`
                    : '';
                  const badgeLbl = access || kind;
                  return `<div class="zl-row zl-row-static">
                    <div class="zl-col-4 zl-mono zl-cell-title zl-trunc" title="${hk(name)}">${h(name)}</div>
                    <div class="zl-col-3"><span class="zl-badge ${access.includes('write') ? 'peach' : 'green'}" title="${hk(badgeLbl)}">${h(badgeLbl)}</span></div>
                    <div class="zl-col-5 zl-right zl-mono zl-cell-muted zl-detail-row-act">${hasLines ? lineChipsHtml(rawLines, prog.path, `${name} · ${badgeLbl}`) : (cvEnabled ? `<span>${h(kind)}</span>${findBtn}` : `<span>${h(kind)}</span>`)}</div>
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

        ${(!calls.length && !copies.length && !dataRefs.length && !rules.length) ? '<div class="zl-empty">No call, copybook, data, or business rule details recorded for this member.</div>' : ''}
      </div>
    `;

    const crumbSlot = document.getElementById('zl-prog-crumb');
    if (crumbSlot) {
      const rootLabel = isProgramsList ? 'Programs' : (String(backLabel || '').replace(/^Back to\s+/i, '').trim() || 'Back');
      const crumbs = [{ label: rootLabel, onClick: goBack }];
      trail.forEach((prev, idx) => {
        crumbs.push({
          label: prev.name,
          onClick: () => renderProgramDetail(prev, returnFn, backLabel, { trail: trail.slice(0, idx) }),
        });
      });
      crumbs.push({ label: prog.name });
      const navEl = buildBreadcrumb(crumbs);
      if (typeof crumbSlot.replaceWith === 'function') crumbSlot.replaceWith(navEl);
      else if (crumbSlot.parentNode?.replaceChild) crumbSlot.parentNode.replaceChild(navEl, crumbSlot);
      else crumbSlot.appendChild?.(navEl);
    }

    document.getElementById('zl-prog-back').addEventListener('click', goBack);
    const actionsRight = main.querySelector('.zl-detail-actions-right');
    if (actionsRight) {
      const pinBtn = S.renderPinButton?.({
        key: `file:${prog.path}`,
        label: prog.name,
        sub: prog.path,
        kind: 'Program',
        view: 'programs',
        detail: prog.path,
        codePath: prog.path,
      });
      if (pinBtn) actionsRight.appendChild(pinBtn);
      const isProgramsRoute = isProgramsList || S.getCurrentView?.() === 'programs';
      const copyOpts = {
        title: `Copy shareable link to ${prog.name}`,
      };
      if (!isProgramsRoute && prog.path) {
        copyOpts.hash = `#view=programs&detail=${encodeURIComponent(String(prog.path)).replace(/%2F/gi, '/')}`;
      }
      const copyBtn = S.renderCopyLinkButton?.(copyOpts);
      if (copyBtn) actionsRight.appendChild(copyBtn);
    }
    document.getElementById('zl-prog-source')?.addEventListener('click', (ev) => openCode(prog.path, { label: prog.name, triggerEl: ev.currentTarget }));
    document.getElementById('zl-prog-export-spec')?.addEventListener('click', (ev) => openSpecModal(prog, ev.currentTarget));
    document.getElementById('zl-prog-path-btn')?.addEventListener('click', (ev) => openCode(prog.path, { label: prog.name, triggerEl: ev.currentTarget }));
    document.getElementById('zl-prog-impact')?.addEventListener('click', () => window.ZL_OPEN_IMPACT?.('f:' + prog.path));
    document.getElementById('zl-prog-crud')?.addEventListener('click', () => window.ZL_OPEN_CRUD?.(prog.name));
    document.getElementById('zl-prog-map')?.addEventListener('click', () => openInMap('f:' + prog.path));
    main.querySelectorAll('[data-prog-line]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        openCode(btn.dataset.progLinePath || prog.path, {
          line: +btn.dataset.progLine || 1,
          label: prog.name,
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
    bindRowActivation(main, '.zl-prog-call[data-target]', (el) => {
      const t = el.dataset.target;
      const f = fileByPath.get(t);
      if (!f || f.p === prog.path) return;
      const nextProg = {
        path: f.p,
        name: f.name || f.p.split('/').pop(),
        lang: langOf(f),
        desc: f.d || '',
        loc: f.loc || 0,
      };
      const nextTrail = [...trail.filter((x) => x.path !== nextProg.path), prog];
      renderProgramDetail(nextProg, returnFn || renderPrograms, backLabel, { trail: nextTrail });
    });
  }

  function renderPrograms() {
    const main = S.main;
    if (!main) return;
    const rtRoot = (S.G || G || {}).runtime;
    const hasRuntime = Boolean(rtRoot && rtRoot.hasStats);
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
          ${searchBoxHtml('zl-prog-search', 'Search program, path, or summary...', query)}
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
    let currentSlice = [];
    const activateProgRow = (el) => {
      const it = currentSlice[+el.dataset.pidx];
      if (it) renderProgramDetail(it, renderPrograms);
    };

    const renderProgRowHtml = (r, i, cvEnabled) => {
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
      const langLabel = formatLangLabel(r.lang);
      const rtHtml = hasRuntime && r.runtime ? runtimeBadgeHtml(r.runtime) : '';
      return `
        <div class="zl-row" tabindex="0" role="button" data-pidx="${i}" data-path="${hk(r.path)}" title="${hk(r.name)} (${hk(r.path)}) — Click to inspect details">
          <div class="zl-col-2 zl-mono zl-cell-title zl-trunc" title="${hk(r.path)}">${h(r.name)}</div>
          <div class="${langColCls} zl-prog-lang-cell"><span class="zl-badge ${r.lang === 'COBOL' ? '' : r.lang === 'COPYBOOK' || r.lang === 'BMS' ? 'blue' : 'muted'}" title="${hk(langLabel)}">${h(langLabel)}</span>${rtHtml}</div>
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
    };

    const bindProgRowRange = (slice, rowNodes) => {
      if (!rowNodes.length) return;
      bindRowActivation({ querySelectorAll: () => rowNodes }, '.zl-row', activateProgRow);
      for (const row of rowNodes) {
        row.querySelectorAll('[data-prog-map]').forEach((btn) => {
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            const r = slice[+btn.dataset.progMap];
            if (r) openInMap('f:' + r.path);
          });
        });
        row.querySelectorAll('[data-prog-vs]').forEach((lnk) => {
          lnk.addEventListener('click', (ev) => {
            ev.stopPropagation();
          });
        });
        row.querySelectorAll('[data-prog-code]').forEach((btn) => {
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            const r = slice[+btn.dataset.progCode];
            if (r && r.path) openCode(r.path, { label: r.name, triggerEl: btn });
          });
        });
        row.querySelectorAll('[data-prog-test]').forEach((btn) => {
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation();
          });
        });
      }
    };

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
      if (page > pages) { page = pages; progState.page = page; }
      const start = (page - 1) * PAGE_SIZE;
      const slice = list.slice(start, start + PAGE_SIZE);
      currentSlice = slice;

      empty.hidden = total > 0;
      const cvEnabled = hasCodeViewer();
      body.innerHTML = slice.map((r, i) => renderProgRowHtml(r, i, cvEnabled)).join('');
      bindProgRowRange(slice, [...body.querySelectorAll('.zl-row')]);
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
    nextBtn.addEventListener('click', () => { if (!nextBtn.disabled) { page++; syncProgState(); draw(); } });
    S.bindListKeyNav?.(main, {
      rowSelector: '.zl-row',
      onActivate: activateProgRow,
      onPrevPage: () => { if (page > 1) { page--; syncProgState(); draw(); } },
      onNextPage: () => { if (!nextBtn.disabled) { page++; syncProgState(); draw(); } },
    });
    draw();
  }

  S.renderProgramDetail = renderProgramDetail;
  S.registerDetailHandler?.('programs', (detailParam, opts = {}) => {
    const prog = findProgByParam(detailParam);
    if (!prog) return false;
    renderProgramDetail(prog, renderPrograms, 'Back to Programs', {
      skipPush: Boolean(opts?.skipPush),
      fromHash: Boolean(opts?.fromHash),
    });
    return true;
  });
  S.registerView('programs', renderPrograms);
})();
