// lucille: Workspace-wide Code Search modal (Ctrl/Cmd+Shift+F).
// Talks to live server via GET /api/source/grep when window.FLOORPLAN_SERVER?.sourceGrep === true,
// and falls back gracefully to client-side indexed search across G.files, G.rules, G.code,
// and embedded dataset/DDL/DBD excerpts offline.
// Exposes window.ZL_OPEN_CODE_SEARCH(initialQuery, opts) and window.ZL_CODE_SEARCH.
(() => {
  const SC = window.Floorplan;
  if (!SC) return;

  const escHtml = (s) => String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
  const escAttr = (s) => escHtml(s).replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  const h = SC.h || escHtml;
  const hk = SC.hk || escAttr;

  const getGraph = () => SC.graph || {};
  const isLiveGrep = () => Boolean(window.FLOORPLAN_SERVER && window.FLOORPLAN_SERVER.sourceGrep === true);

  const DEBOUNCE_MS = 180;
  const MAX_LIMIT = 200;
  const MAX_PER_FILE = 25;

  // ---------- Pure Helpers (paths, languages, domains, syntax-aware snippets) ----------
  function normalizePath(raw) {
    let p = String(raw || '').trim();
    if (!p) return '';
    if (p.startsWith('f:') || p.startsWith('m:')) p = p.slice(2);
    p = p.replace(/\\/g, '/');
    while (p.startsWith('./')) p = p.slice(2);
    return p;
  }

  function detectLang(langHint, kindHint, path) {
    const l = String(langHint || '').trim().toUpperCase();
    const k = String(kindHint || '').trim().toUpperCase();
    const ext = String(path || '').split('.').pop().toLowerCase();

    if (l === 'BMS' || k === 'BMS' || ext === 'bms') return 'BMS';
    if (l === 'MFS' || k === 'MFS' || ext === 'mfs') return 'MFS';
    if (l === 'CSD' || k === 'CSD' || ext === 'csd') return 'CSD';
    if (l === 'DBD' || k === 'DBD' || ext === 'dbd') return 'DBD';
    if (l === 'PSB' || l === 'IMSGEN' || k === 'PSB' || k === 'IMSGEN' || ext === 'psb') return 'PSB';
    if (l === 'DDL' || k === 'DDL' || l === 'SQL' || ext === 'sql' || ext === 'ddl') return 'SQL';
    if (k === 'JOB' || k === 'PROC' || l === 'JCL' || ext === 'jcl' || ext === 'proc' || ext === 'prc' || ext === 'cntl') return 'JCL';
    if (k === 'EXEC' || l === 'REXX' || ext === 'rexx' || ext === 'rex') return 'REXX';
    if (l === 'PL/I' || l === 'PL1' || l === 'PLI' || ext === 'pli' || ext === 'pl1' || ext === 'inc') return 'PL/I';
    if (l === 'ASSEMBLER' || l === 'HLASM' || l === 'ASM' || ext === 'asm' || ext === 'hlasm' || ext === 'mac' || ext === 'mlc') return 'HLASM';
    if (l === 'COBOL' || k === 'COPYBOOK' || ext === 'cbl' || ext === 'cob' || ext === 'cpy' || ext === 'cobol' || ext === 'copy' || ext === 'cut') return 'COBOL';
    if (l === 'DEFINITION' || l === 'DEFS') return 'Definition';
    return l || 'TEXT';
  }

  const LANG_ACRONYMS = new Set([
    'COBOL', 'JCL', 'BMS', 'ASM', 'HLASM', 'REXX', 'PL/I', 'PLI', 'MFS', 'DDL', 'DBD', 'PSB', 'CSD', 'SQL',
  ]);
  const LANG_ORDER = ['COBOL', 'Copybook', 'JCL', 'PL/I', 'HLASM', 'REXX', 'Definition'];

  function formatLangLabel(raw) {
    const up = String(raw || '').trim().toUpperCase();
    if (!up || up === 'ALL') return 'All';
    if (up === 'ASSEMBLER' || up === 'ASM' || up === 'HLASM') return 'HLASM';
    if (up === 'PL1' || up === 'PLI' || up === 'PL/I') return 'PL/I';
    if (up === 'COPYBOOK') return 'Copybook';
    if (up === 'DEFINITION' || up === 'DEFS') return 'Definition';
    if (LANG_ACRONYMS.has(up)) return up;
    return up.charAt(0) + up.slice(1).toLowerCase();
  }

  function canonicalLangKey(raw) {
    const up = String(raw || '').trim().toUpperCase();
    if (up === 'ASSEMBLER' || up === 'ASM' || up === 'HLASM') return 'HLASM';
    if (up === 'PL1' || up === 'PLI' || up === 'PL/I') return 'PL/I';
    if (up === 'DEFINITION' || up === 'DEFS') return 'DEFINITION';
    return up;
  }

  // Lightweight syntax highlighter for single-line search snippets (always escapes raw text)
  const SNIP_KW = new Set([
    'ACCEPT', 'ADD', 'ALTER', 'AND', 'ASSIGN', 'BEGIN', 'BY', 'CALL', 'CICS', 'CLOSE', 'COMPUTE',
    'COPY', 'CREATE', 'CSECT', 'DCL', 'DECLARE', 'DEFINE', 'DELETE', 'DISPLAY', 'DIVIDE', 'DIVISION',
    'DLI', 'DO', 'DSECT', 'ELSE', 'END', 'END-EXEC', 'END-IF', 'END-PERFORM', 'EVALUATE', 'EXEC',
    'EXIT', 'FD', 'FETCH', 'FILE', 'FROM', 'GO', 'GOBACK', 'IF', 'INCLUDE', 'INITIALIZE', 'INSERT',
    'INTO', 'JOB', 'LINK', 'MOVE', 'MULTIPLY', 'NOT', 'OPEN', 'OR', 'PCB', 'PEND', 'PERFORM', 'PGM',
    'PIC', 'PICTURE', 'PROC', 'PROCEDURE', 'PROGRAM-ID', 'READ', 'RETURN', 'REWRITE', 'SEARCH',
    'SECTION', 'SEGM', 'SELECT', 'SEND', 'SET', 'SQL', 'START', 'STOP', 'STRING', 'SUBTRACT',
    'TABLE', 'THEN', 'TO', 'UNTIL', 'UPDATE', 'USING', 'VALUE', 'WHEN', 'WHERE', 'WHILE', 'WRITE',
    'XCTL',
  ]);

  function tok(cls, text) {
    return `<span class="zl-cs-tok-${cls}">${escHtml(text)}</span>`;
  }

  function highlightSnippetSegment(seg, lang) {
    if (!seg) return '';
    const L = detectLang(lang, '', '');
    const re = /(\*>.*$|\/\/\*.*$)|('(?:''|[^'])*'|"(?:""|[^"])*")|(\bEXEC\s+(?:CICS|SQL|DLI)\b|\bEND-EXEC\b)|(\b[A-Za-z][A-Za-z0-9-]*\b)|(\b\d+(?:\.\d+)?\b)/gi;
    let out = '';
    let last = 0;
    let m;
    while ((m = re.exec(seg)) !== null) {
      if (m.index > last) out += escHtml(seg.slice(last, m.index));
      const full = m[0];
      if (m[1]) {
        out += tok('cmt', full);
      } else if (m[2]) {
        out += tok('str', full);
      } else if (m[3]) {
        out += tok('exec', full);
      } else if (m[4]) {
        const up = full.toUpperCase();
        if (SNIP_KW.has(up) || (L === 'JCL' && (up === 'DD' || up === 'DSN' || up === 'DISP' || up === 'SYSOUT'))) {
          out += tok('kw', full);
        } else {
          out += escHtml(full);
        }
      } else if (m[5]) {
        out += tok('num', full);
      } else {
        out += escHtml(full);
      }
      last = m.index + full.length;
    }
    if (last < seg.length) out += escHtml(seg.slice(last));
    return out;
  }

  function renderHighlightedSnippet(rawText, start, end, lang) {
    const text = String(rawText ?? '');
    if (!text) return '';
    const hasSpan = typeof start === 'number' && typeof end === 'number'
      && Number.isFinite(start) && Number.isFinite(end)
      && start >= 0 && end > start && start < text.length;

    const leadSpaces = text.length - text.trimStart().length;
    const stripLead = hasSpan ? Math.min(leadSpaces, start) : leadSpaces;
    let view = text.slice(stripLead);
    let s = hasSpan ? start - stripLead : -1;
    let e = hasSpan ? Math.min(view.length, end - stripLead) : -1;

    let prefixEllipsis = false;
    if (hasSpan && s > 88) {
      const cut = Math.max(0, s - 32);
      view = view.slice(cut);
      s -= cut;
      e -= cut;
      prefixEllipsis = true;
    }
    const maxLen = 240;
    let suffixEllipsis = false;
    if (view.length > maxLen) {
      view = view.slice(0, maxLen);
      if (hasSpan && e > maxLen) e = maxLen;
      suffixEllipsis = true;
    }

    const leadHtml = prefixEllipsis ? '<span class="zl-cs-ellipsis">…</span>' : '';
    const tailHtml = suffixEllipsis ? '<span class="zl-cs-ellipsis">…</span>' : '';
    if (!hasSpan || s < 0 || e <= s || s >= view.length) {
      return leadHtml + highlightSnippetSegment(view, lang) + tailHtml;
    }
    const before = view.slice(0, s);
    const hit = view.slice(s, e);
    const after = view.slice(e);
    return (
      leadHtml
      + highlightSnippetSegment(before, lang)
      + `<mark class="zl-cs-mark">${escHtml(hit)}</mark>`
      + highlightSnippetSegment(after, lang)
      + tailHtml
    );
  }

  // ---------- Graph Index (files, languages, domains) ----------
  let cachedGraphRef = null;
  let filesByPath = new Map();
  let filesByMember = new Map();
  let langPills = [];
  let domainOptions = [];
  let fileDomainSets = new Map();

  function rebuildGraphIndex() {
    const G = getGraph();
    cachedGraphRef = G;
    filesByPath = new Map();
    filesByMember = new Map();
    fileDomainSets = new Map();

    const files = Array.isArray(G.files) ? G.files : [];
    const nodes = Array.isArray(G.nodes) ? G.nodes : [];

    const nodeById = new Map();
    const nodeParent = new Map();
    for (const n of nodes) {
      if (!n || !n.id) continue;
      nodeById.set(n.id, n);
      nodeParent.set(n.id, n.parent || '');
    }

    const rootDomain = (id) => {
      let cur = String(id || '');
      let guard = 0;
      while (cur && nodeParent.get(cur) && guard++ < 8) {
        cur = nodeParent.get(cur);
      }
      return cur;
    };

    const langMap = new Map(); // canonicalKey -> { value, label }
    let hasCopybook = false;

    for (const f of files) {
      if (!f || !f.p) continue;
      const norm = normalizePath(f.p);
      filesByPath.set(norm, f);
      const nameUp = String(f.name || norm.split('/').pop() || '').replace(/\.[^.]+$/, '').toUpperCase();
      if (nameUp && !filesByMember.has(nameUp)) filesByMember.set(nameUp, norm);

      const rawLang = String(f.l || '').trim();
      if (rawLang) {
        const key = canonicalLangKey(rawLang);
        if (!langMap.has(key)) {
          langMap.set(key, { value: rawLang, label: formatLangLabel(rawLang) });
        }
      }
      if (String(f.kind || '').trim().toLowerCase() === 'copybook') {
        hasCopybook = true;
      }

      const dset = new Set();
      const ownerId = String(f.n || f.parent || '');
      if (ownerId) {
        dset.add(ownerId.toLowerCase());
        const ownerNode = nodeById.get(ownerId);
        if (ownerNode && ownerNode.label) dset.add(String(ownerNode.label).toLowerCase());
        const rootId = rootDomain(ownerId);
        if (rootId) {
          dset.add(rootId.toLowerCase());
          const rootNode = nodeById.get(rootId);
          if (rootNode && rootNode.label) dset.add(String(rootNode.label).toLowerCase());
        }
      }
      fileDomainSets.set(norm, dset);
    }

    const pills = [{ value: '', label: 'All' }];
    const collected = [...langMap.values()];
    if (hasCopybook && !collected.some((p) => p.label === 'Copybook')) {
      collected.push({ value: 'copybook', label: 'Copybook' });
    }
    collected.sort((a, b) => {
      const ia = LANG_ORDER.indexOf(a.label);
      const ib = LANG_ORDER.indexOf(b.label);
      if (ia >= 0 && ib >= 0) return ia - ib;
      if (ia >= 0) return -1;
      if (ib >= 0) return 1;
      return a.label.localeCompare(b.label);
    });
    for (const item of collected) pills.push(item);
    langPills = pills;

    const areaNodes = nodes.filter((n) => n && n.id && String(n.id).startsWith('area.'));
    const domNodes = areaNodes.length
      ? areaNodes
      : nodes.filter((n) => n && n.id && !n.parent && !String(n.id).startsWith('ext.'));
    domainOptions = domNodes
      .map((n) => ({ id: String(n.id), label: String(n.label || n.id) }))
      .sort((a, b) => a.label.localeCompare(b.label));
  }

  function ensureGraphIndex() {
    if (cachedGraphRef !== getGraph()) rebuildGraphIndex();
  }

  function resolveLangOption(rawLang) {
    ensureGraphIndex();
    const trimmed = String(rawLang || '').trim();
    if (!trimmed || trimmed.toLowerCase() === 'all') return '';
    const wantLow = trimmed.toLowerCase();
    const wantCanon = canonicalLangKey(trimmed);
    for (const pill of langPills) {
      if (!pill.value) continue;
      if (pill.value.toLowerCase() === wantLow || pill.label.toLowerCase() === wantLow) {
        return pill.value;
      }
      if (canonicalLangKey(pill.value) === wantCanon) {
        return pill.value;
      }
    }
    return trimmed;
  }

  function resolveDomainOption(rawDomain) {
    ensureGraphIndex();
    const trimmed = String(rawDomain || '').trim();
    if (!trimmed) return '';
    const low = trimmed.toLowerCase();
    for (const dom of domainOptions) {
      if (dom.id.toLowerCase() === low || dom.label.toLowerCase() === low) {
        return dom.id;
      }
    }
    return trimmed;
  }

  // ---------- Offline / Static Fallback Search ----------
  function compileOfflineMatcher(query, caseSensitive, useRegex) {
    if (useRegex) {
      let re;
      try {
        re = new RegExp(query, caseSensitive ? '' : 'i');
      } catch (err) {
        return { error: `Invalid regular expression: ${err && err.message ? err.message : String(err)}` };
      }
      return {
        find(text) {
          const str = String(text ?? '');
          const m = re.exec(str);
          if (!m) return null;
          const len = m[0].length;
          return {
            start: m.index,
            end: len > 0 ? m.index + len : Math.min(str.length, m.index + 1),
          };
        },
      };
    }
    const needle = caseSensitive ? query : query.toLowerCase();
    return {
      find(text) {
        const str = String(text ?? '');
        const hay = caseSensitive ? str : str.toLowerCase();
        const idx = hay.indexOf(needle);
        if (idx < 0) return null;
        return { start: idx, end: idx + needle.length };
      },
    };
  }

  function matchesOfflineFilters(fMeta, path, langFilter, domainFilter, fallbackLang = '', fallbackKind = '') {
    if (langFilter) {
      const wantLow = langFilter.toLowerCase();
      const wantCanon = canonicalLangKey(langFilter);
      const fl = String((fMeta && fMeta.l) || fallbackLang || '').trim();
      const fk = String((fMeta && fMeta.kind) || fallbackKind || '').trim();
      const det = detectLang(fl, fk, path);
      const ok = fl.toLowerCase() === wantLow
        || fk.toLowerCase() === wantLow
        || det.toLowerCase() === wantLow
        || canonicalLangKey(fl) === wantCanon
        || canonicalLangKey(det) === wantCanon;
      if (!ok) return false;
    }
    if (domainFilter) {
      const wantDom = domainFilter.toLowerCase();
      const dset = fileDomainSets.get(path);
      if (!dset || !dset.has(wantDom)) return false;
    }
    return true;
  }

  function searchOffline(query, opts = {}) {
    ensureGraphIndex();
    const G = getGraph();
    const q = String(query || '').trim();
    const caseSensitive = Boolean(opts.caseSensitive);
    const useRegex = Boolean(opts.regex);
    const langFilter = String(opts.lang || '').trim();
    const domainFilter = String(opts.domain || '').trim();
    const limit = Math.max(1, Math.min(MAX_LIMIT, Number(opts.limit) || MAX_LIMIT));

    if (!q) {
      return {
        query: '',
        caseSensitive,
        regex: useRegex,
        lang: langFilter,
        domain: domainFilter,
        results: [],
        totalMatches: 0,
        filesMatched: 0,
        filesScanned: (G.files || []).length,
        truncated: false,
      };
    }

    const matcher = compileOfflineMatcher(q, caseSensitive, useRegex);
    if (matcher.error) {
      return { error: matcher.error, code: 'bad_request' };
    }

    const groups = new Map();
    const seenKeys = new Set();
    let totalMatches = 0;
    let truncated = false;

    const addHit = (rawPath, line, text, span, fallbackName, fallbackLang, fallbackKind) => {
      const path = normalizePath(rawPath);
      if (!path) return;
      const fMeta = filesByPath.get(path) || null;
      if (!matchesOfflineFilters(fMeta, path, langFilter, domainFilter, fallbackLang, fallbackKind)) return;
      const ln = Math.max(1, Math.floor(Number(line) || 1));
      const trimmedText = String(text ?? '').slice(0, 240);
      const dedup = `${path}|${ln}|${trimmedText}`;
      if (seenKeys.has(dedup)) return;
      seenKeys.add(dedup);

      let grp = groups.get(path);
      if (!grp) {
        const name = (fMeta && fMeta.name) || fallbackName || path.split('/').pop() || path;
        const language = (fMeta && fMeta.l) || fallbackLang || detectLang('', fMeta && fMeta.kind, path);
        const kind = (fMeta && fMeta.kind) || fallbackKind || '';
        grp = { path, name, language, kind, matches: [], totalInFile: 0 };
        groups.set(path, grp);
      }
      grp.totalInFile += 1;
      if (totalMatches >= limit) {
        truncated = true;
        return;
      }
      if (grp.matches.length >= MAX_PER_FILE) {
        truncated = true;
        return;
      }
      grp.matches.push({
        line: ln,
        start: span ? span.start : 0,
        end: span ? Math.min(trimmedText.length, span.end) : 0,
        text: trimmedText,
      });
      totalMatches += 1;
    };

    // 1. G.files (name, path, description, symbols)
    let filesScanned = 0;
    for (const f of G.files || []) {
      if (!f || !f.p) continue;
      const path = normalizePath(f.p);
      if (!matchesOfflineFilters(f, path, langFilter, domainFilter)) continue;
      filesScanned += 1;

      const nameStr = String(f.name || path.split('/').pop() || '');
      const nameHit = matcher.find(nameStr);
      const pathHit = !nameHit ? matcher.find(path) : null;
      if (nameHit) {
        addHit(path, 1, `${nameStr} — ${path}`, nameHit);
      } else if (pathHit) {
        addHit(path, 1, path, pathHit);
      }
      if (f.d) {
        const descHit = matcher.find(String(f.d));
        if (descHit) addHit(path, 1, String(f.d), descHit);
      }
      if (Array.isArray(f.s)) {
        for (const sym of f.s) {
          if (!Array.isArray(sym) || !sym[0]) continue;
          const symKind = sym[1] ? `${sym[1]} ` : '';
          const text = `${symKind}${sym[0]}`;
          const span = matcher.find(text);
          if (span) addHit(path, Number(sym[2]) || 1, text, span);
        }
      }
    }

    // 2. G.rules (rule text, paragraph)
    const rulesMap = G.rules || {};
    for (const [ownerRaw, rawEntry] of Object.entries(rulesMap)) {
      const ownerPath = normalizePath(ownerRaw);
      const list = Array.isArray(rawEntry)
        ? rawEntry
        : (rawEntry && Array.isArray(rawEntry.rules) ? rawEntry.rules : []);
      for (const r of list) {
        let text = '';
        let line = 1;
        let para = '';
        let member = '';
        if (Array.isArray(r)) {
          text = String(r[0] || '');
          line = Math.max(1, Number(r[2]) || 1);
          para = r[4] ? String(r[4]) : '';
          member = r[5] ? String(r[5]) : '';
        } else if (r && typeof r === 'object') {
          text = String(r.summary || r.rule || r.text || '');
          line = Math.max(1, Number(r.line) || 1);
          para = r.paragraph || r.para ? String(r.paragraph || r.para) : '';
          member = r.member || r.copybook ? String(r.member || r.copybook) : '';
        }
        if (!text && !para) continue;
        const memberKey = member.replace(/\.[^.]+$/, '').toUpperCase();
        const targetPath = (memberKey && filesByMember.get(memberKey)) || ownerPath;
        const snippet = para ? `${para}: ${text}` : text;
        const span = matcher.find(snippet);
        if (span) addHit(targetPath, line, snippet, span);
      }
    }

    // 3. G.code (calls, copybooks, data)
    for (const [srcRaw, entry] of Object.entries(G.code || {})) {
      if (!entry || typeof entry !== 'object') continue;
      const srcPath = normalizePath(srcRaw);
      for (const c of Array.isArray(entry.calls) ? entry.calls : []) {
        const name = String(Array.isArray(c) ? (c[0] || '') : (c.name || c.target || ''));
        const lines = Array.isArray(c) && Array.isArray(c[1]) ? c[1] : (Array.isArray(c?.lines) ? c.lines : []);
        const via = Array.isArray(c) ? String(c[3] || '') : String(c?.via || '');
        if (!name) continue;
        const snippet = via ? `CALL ${name} (${via})` : `CALL ${name}`;
        const span = matcher.find(snippet);
        if (span) addHit(srcPath, Number(lines[0]) || 1, snippet, span);
      }
      for (const c of Array.isArray(entry.copies) ? entry.copies : []) {
        const name = String(Array.isArray(c) ? (c[0] || '') : (c.name || ''));
        const lines = Array.isArray(c) && Array.isArray(c[1]) ? c[1] : (Array.isArray(c?.lines) ? c.lines : []);
        if (!name) continue;
        const snippet = `COPY ${name}`;
        const span = matcher.find(snippet);
        if (span) addHit(srcPath, Number(lines[0]) || 1, snippet, span);
      }
      for (const d of Array.isArray(entry.data) ? entry.data : []) {
        const name = String(Array.isArray(d) ? (d[0] || '') : (d.name || ''));
        const kind = String(Array.isArray(d) ? (d[1] || '') : (d.kind || ''));
        const access = String(Array.isArray(d) ? (d[2] || '') : (d.access || ''));
        const lines = Array.isArray(d) && Array.isArray(d[3]) ? d[3] : (Array.isArray(d?.lines) ? d.lines : []);
        if (!name) continue;
        const snippet = `${access ? access + ' ' : ''}${name}${kind ? ' (' + kind + ')' : ''}`;
        const span = matcher.find(snippet);
        if (span) addHit(srcPath, Number(lines[0]) || 1, snippet, span);
      }
    }

    // 4. Embedded dataset layout excerpts (G.datasets[*].layouts[*].source.text)
    for (const ds of G.datasets || []) {
      for (const lay of (ds && ds.layouts) || []) {
        const src = lay && lay.source;
        if (!src || typeof src.text !== 'string' || !src.text) continue;
        const path = normalizePath(src.path || (ds && ds.name) || '');
        if (!path) continue;
        const baseLine = Math.max(1, Number(src.line) || 1);
        const lines = src.text.split(/\r\n|\n|\r/);
        for (let i = 0; i < lines.length; i += 1) {
          const span = matcher.find(lines[i]);
          if (span) {
            addHit(path, baseLine + i, lines[i], span, (ds && ds.name) || '', 'COBOL', 'copybook');
          }
        }
      }
    }

    // 5. Embedded DDL / DBD / schema excerpts (G.devres[*].schema.text)
    for (const dr of G.devres || []) {
      const sch = dr && dr.schema;
      if (!sch || typeof sch.text !== 'string' || !sch.text) continue;
      const path = normalizePath(sch.source || dr.file || dr.name || '');
      if (!path) continue;
      const lines = sch.text.split(/\r\n|\n|\r/);
      for (let i = 0; i < lines.length; i += 1) {
        const span = matcher.find(lines[i]);
        if (span) {
          addHit(path, 1 + i, lines[i], span, dr.name || '', 'definition', dr.kind || 'ddl');
        }
      }
    }

    const results = [...groups.values()].filter((g) => g.matches.length > 0);
    return {
      query: q,
      caseSensitive,
      regex: useRegex,
      lang: langFilter,
      domain: domainFilter,
      results,
      totalMatches,
      filesMatched: results.length,
      filesScanned,
      truncated,
    };
  }

  // ---------- Inline SVG Icons (CSP-safe) ----------
  const ICO = {
    search: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>',
    close: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>',
    file: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>',
    info: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>',
  };

  // ---------- Styles (Catppuccin Frappé + Light Theme, WCAG AA) ----------
  const style = document.createElement('style');
  style.textContent = `
#zl-code-search {
  position: fixed;
  inset: 0;
  z-index: 1022;
  background: var(--scrim, rgba(35, 38, 52, .62));
  display: flex;
  align-items: flex-start;
  justify-content: center;
  padding: min(9vh, 76px) 16px 24px;
  font-family: var(--sans, 'Inter', system-ui, -apple-system, sans-serif);
  color: var(--frappe-text, var(--text, #c6d0f5));
  opacity: 0;
  pointer-events: none;
  transition: opacity 160ms ease;
}
#zl-code-search.is-open {
  opacity: 1;
  pointer-events: auto;
}
#zl-code-search[hidden] { display: none; }

.zl-cs-dialog {
  width: min(820px, calc(100vw - 32px));
  max-height: min(82vh, 740px);
  display: flex;
  flex-direction: column;
  background: var(--frappe-mantle, var(--surface, #292c3c));
  border: 1px solid var(--hair-2, rgba(198, 208, 245, .18));
  border-radius: 12px;
  box-shadow: 0 24px 64px rgba(0, 0, 0, .55);
  overflow: hidden;
  min-width: 0;
  opacity: 0;
  transform: translate3d(0, -10px, 0) scale(0.975);
  will-change: transform, opacity;
  transition: transform 180ms cubic-bezier(.22, 1, .36, 1), opacity 160ms ease;
}
#zl-code-search.is-open .zl-cs-dialog {
  opacity: 1;
  transform: none;
}

.zl-cs-hdr {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 14px;
  border-bottom: 1px solid var(--hair, rgba(198, 208, 245, .10));
  background: var(--frappe-base, var(--bg, #303446));
  flex: none;
  min-width: 0;
}
.zl-cs-hdr.is-invalid {
  box-shadow: inset 0 -2px 0 var(--frappe-red, #e78284);
}
.zl-cs-ico {
  width: 17px;
  height: 17px;
  color: var(--frappe-subtext0, var(--text-3, #a5adce));
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.zl-cs-ico svg { width: 17px; height: 17px; }

.zl-cs-input {
  flex: 1;
  min-width: 0;
  background: transparent;
  border: 0;
  color: var(--frappe-text, var(--text, #c6d0f5));
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 13.5px;
  line-height: 1.4;
  padding: 4px 2px;
  outline: none;
}
.zl-cs-input::placeholder {
  font-family: var(--sans, 'Inter', system-ui, sans-serif);
  color: var(--frappe-subtext0, var(--text-3, #a5adce));
}

.zl-cs-toggles {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: none;
}
.zl-cs-toggle,
.zl-cs-icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 30px;
  height: 28px;
  padding: 0 7px;
  border-radius: 6px;
  border: 1px solid var(--hair-2, rgba(198, 208, 245, .18));
  background: var(--frappe-surface0, var(--raise, #414559));
  color: var(--frappe-subtext1, var(--text-2, #b5bfe2));
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}
.zl-cs-toggle:hover,
.zl-cs-icon-btn:hover {
  color: var(--frappe-text, var(--text, #c6d0f5));
  border-color: var(--frappe-lavender, #babbf1);
}
.zl-cs-toggle[aria-pressed="true"] {
  background: rgba(186, 187, 241, .20);
  border-color: var(--frappe-lavender, #babbf1);
  color: var(--frappe-lavender, #babbf1);
}
.zl-cs-icon-btn {
  border-color: transparent;
  background: transparent;
  padding: 0;
  width: 28px;
}
.zl-cs-icon-btn svg { width: 15px; height: 15px; }
.zl-cs-icon-btn[hidden] { display: none; }

.zl-cs-filters {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding: 8px 14px;
  border-bottom: 1px solid var(--hair, rgba(198, 208, 245, .10));
  background: var(--frappe-mantle, var(--surface, #292c3c));
  flex: none;
  min-width: 0;
}
.zl-cs-pills {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
  min-width: 0;
  flex: 1 1 auto;
}
.zl-cs-pill {
  padding: 3px 9px;
  border-radius: 999px;
  border: 1px solid var(--hair-2, rgba(198, 208, 245, .16));
  background: transparent;
  color: var(--frappe-subtext1, var(--text-2, #b5bfe2));
  font: inherit;
  font-size: 11.5px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
}
.zl-cs-pill:hover {
  color: var(--frappe-text, var(--text, #c6d0f5));
  background: var(--frappe-surface0, var(--raise, #414559));
}
.zl-cs-pill[aria-pressed="true"] {
  background: rgba(186, 187, 241, .18);
  border-color: var(--frappe-lavender, #babbf1);
  color: var(--frappe-lavender, #babbf1);
  font-weight: 600;
}

.zl-cs-domain-wrap {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: none;
  max-width: 100%;
}
.zl-cs-select {
  max-width: 210px;
  height: 28px;
  padding: 0 8px;
  border-radius: 6px;
  border: 1px solid var(--hair-2, rgba(198, 208, 245, .18));
  background: var(--frappe-base, var(--bg, #303446));
  color: var(--frappe-text, var(--text, #c6d0f5));
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}

.zl-cs-banner {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 14px;
  font-size: 12px;
  line-height: 1.4;
  border-bottom: 1px solid var(--hair, rgba(198, 208, 245, .10));
  flex: none;
}
.zl-cs-banner[hidden] { display: none; }
.zl-cs-banner svg { width: 14px; height: 14px; flex: none; }
.zl-cs-banner.is-offline {
  background: rgba(239, 159, 118, .12);
  color: var(--frappe-peach, #ef9f76);
}
.zl-cs-banner.is-error {
  background: rgba(231, 130, 132, .14);
  color: var(--frappe-red, #e78284);
}
.zl-cs-cmd {
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 11.5px;
  padding: 1px 5px;
  border-radius: 4px;
  background: rgba(0, 0, 0, .20);
  color: inherit;
}

.zl-cs-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 14px;
  font-size: 11.5px;
  color: var(--frappe-subtext0, var(--text-3, #a5adce));
  border-bottom: 1px solid var(--hair, rgba(198, 208, 245, .08));
  background: var(--frappe-mantle, var(--surface, #292c3c));
  flex: none;
}

.zl-cs-results {
  flex: 1 1 auto;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 6px 8px 10px;
  min-height: 140px;
}

.zl-cs-empty {
  padding: 36px 20px;
  text-align: center;
  color: var(--frappe-subtext0, var(--text-3, #a5adce));
  font-size: 13px;
  line-height: 1.5;
}
.zl-cs-empty strong {
  color: var(--frappe-text, var(--text, #c6d0f5));
}

.zl-cs-group {
  margin-bottom: 8px;
  border: 1px solid var(--hair, rgba(198, 208, 245, .09));
  border-radius: 8px;
  overflow: hidden;
  background: var(--frappe-base, var(--bg, #303446));
}
.zl-cs-group:last-child { margin-bottom: 0; }

.zl-cs-file-hdr {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 10px;
  border: 0;
  border-bottom: 1px solid var(--hair, rgba(198, 208, 245, .09));
  background: var(--frappe-mantle, var(--surface, #292c3c));
  color: var(--frappe-text, var(--text, #c6d0f5));
  font: inherit;
  font-size: 12px;
  text-align: left;
  cursor: pointer;
  min-width: 0;
}
.zl-cs-file-hdr:hover {
  background: var(--frappe-surface0, var(--raise, #414559));
}
.zl-cs-file-left {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
  flex: 1;
}
.zl-cs-file-left svg {
  width: 13px;
  height: 13px;
  color: var(--frappe-blue, #8caaee);
  flex: none;
}
.zl-cs-file-name {
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-weight: 700;
  color: var(--frappe-text, var(--text, #c6d0f5));
  white-space: nowrap;
}
.zl-cs-file-path {
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 11px;
  color: var(--frappe-subtext0, var(--text-3, #a5adce));
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}
.zl-cs-file-right {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: none;
}
.zl-cs-lang-badge {
  font-size: 10.5px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--frappe-surface0, var(--raise, #414559));
  color: var(--frappe-subtext1, var(--text-2, #b5bfe2));
  white-space: nowrap;
}
.zl-cs-cnt-badge {
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 10.5px;
  color: var(--frappe-subtext0, var(--text-3, #a5adce));
  white-space: nowrap;
}

.zl-cs-row {
  width: 100%;
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 5px 10px;
  border: 0;
  border-left: 2px solid transparent;
  background: transparent;
  color: var(--frappe-text, var(--text, #c6d0f5));
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 12px;
  line-height: 1.5;
  text-align: left;
  cursor: pointer;
  min-width: 0;
}
.zl-cs-row:hover,
.zl-cs-row.is-active {
  background: var(--frappe-surface0, var(--raise, #414559));
  border-left-color: var(--frappe-lavender, #babbf1);
}
.zl-cs-ln {
  flex: none;
  min-width: 44px;
  color: var(--frappe-subtext0, var(--text-3, #a5adce));
  font-size: 11px;
  text-align: right;
  user-select: none;
}
.zl-cs-row.is-active .zl-cs-ln {
  color: var(--frappe-lavender, #babbf1);
  font-weight: 600;
}
.zl-cs-snip {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: pre;
}
.zl-cs-ellipsis {
  color: var(--frappe-subtext0, var(--text-3, #a5adce));
}

.zl-cs-mark {
  background: rgba(229, 200, 144, .30);
  color: var(--frappe-text, #eff1f5);
  border-radius: 3px;
  padding: 0 2px;
  box-shadow: inset 0 0 0 1px rgba(229, 200, 144, .55);
}

/* Syntax token colors (Catppuccin Frappé dark) */
.zl-cs-tok-kw { color: var(--frappe-mauve, #ca9ee6); }
.zl-cs-tok-exec { color: var(--frappe-peach, #ef9f76); font-weight: 600; }
.zl-cs-tok-str { color: var(--frappe-green, #a6d189); }
.zl-cs-tok-num { color: var(--frappe-yellow, #e5c890); }
.zl-cs-tok-cmt { color: var(--frappe-subtext0, #838ba7); font-style: italic; }

.zl-cs-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 14px;
  border-top: 1px solid var(--hair, rgba(198, 208, 245, .10));
  background: var(--frappe-mantle, var(--surface, #292c3c));
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 11px;
  color: var(--frappe-subtext0, var(--text-3, #a5adce));
  flex: none;
}

#zl-code-search *:focus-visible {
  outline: 2px solid var(--frappe-lavender, #babbf1);
  outline-offset: 1px;
}

/* Light theme WCAG AA overrides */
:root[data-theme="light"] .zl-cs-toggle[aria-pressed="true"],
:root[data-theme="light"] .zl-cs-pill[aria-pressed="true"] {
  background: rgba(88, 90, 138, .14);
  border-color: #585a8a;
  color: #3f4170;
}
:root[data-theme="light"] .zl-cs-banner.is-offline {
  background: rgba(180, 83, 9, .10);
  color: #92400e;
}
:root[data-theme="light"] .zl-cs-banner.is-error {
  background: rgba(185, 28, 28, .10);
  color: #991b1b;
}
:root[data-theme="light"] .zl-cs-cmd {
  background: rgba(0, 0, 0, .07);
}
:root[data-theme="light"] .zl-cs-mark {
  background: rgba(234, 179, 8, .35);
  color: #1e2030;
  box-shadow: inset 0 0 0 1px rgba(161, 98, 7, .55);
}
:root[data-theme="light"] .zl-cs-tok-kw { color: #7c3aed; }
:root[data-theme="light"] .zl-cs-tok-exec { color: #b45309; }
:root[data-theme="light"] .zl-cs-tok-str { color: #2e6f46; }
:root[data-theme="light"] .zl-cs-tok-num { color: #a16207; }
:root[data-theme="light"] .zl-cs-tok-cmt { color: #64748b; }

/* Responsive mobile sheet (<= 768px, zero horizontal overflow) */
@media (max-width: 768px) {
  #zl-code-search {
    padding: 0;
    align-items: stretch;
  }
  .zl-cs-dialog {
    width: 100%;
    max-width: 100%;
    height: 100%;
    max-height: 100%;
    border-radius: 0;
    border: 0;
  }
  .zl-cs-hdr {
    padding: 8px 10px;
    gap: 6px;
  }
  .zl-cs-toggle,
  .zl-cs-icon-btn {
    min-height: 36px;
    min-width: 36px;
  }
  .zl-cs-filters {
    padding: 8px 10px;
    gap: 8px;
  }
  .zl-cs-domain-wrap,
  .zl-cs-select {
    width: 100%;
    max-width: 100%;
  }
  .zl-cs-file-path { display: none; }
  .zl-cs-foot {
    flex-wrap: wrap;
    font-size: 10.5px;
    padding: 8px 10px;
  }
}

.zl-code-skeleton {
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.zl-cs-skeleton-label {
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 11.5px;
  color: var(--frappe-subtext0, var(--text-3, #a5adce));
}
.zl-cs-skeleton-row {
  display: flex;
  align-items: center;
  gap: 10px;
}
.zl-cs-skeleton-ln {
  width: 34px;
  height: 11px;
  border-radius: 4px;
  flex-shrink: 0;
  background: var(--frappe-surface0, rgba(198, 208, 245, .10));
}
.zl-cs-skeleton-bar {
  height: 12px;
  border-radius: 4px;
  background: linear-gradient(
    90deg,
    var(--frappe-surface0, rgba(198, 208, 245, .08)) 25%,
    var(--frappe-surface1, rgba(198, 208, 245, .18)) 50%,
    var(--frappe-surface0, rgba(198, 208, 245, .08)) 75%
  );
  background-size: 200% 100%;
  animation: zl-cs-shimmer 1.35s ease-in-out infinite;
}
@keyframes zl-cs-shimmer {
  0% { background-position: 200% 0; }
  100% { background-position: -200% 0; }
}
:root[data-theme="light"] .zl-cs-skeleton-ln {
  background: rgba(15, 23, 42, .08);
}
:root[data-theme="light"] .zl-cs-skeleton-bar {
  background: linear-gradient(
    90deg,
    rgba(15, 23, 42, .06) 25%,
    rgba(15, 23, 42, .14) 50%,
    rgba(15, 23, 42, .06) 75%
  );
  background-size: 200% 100%;
}

@media (prefers-reduced-motion: reduce) {
  #zl-code-search,
  .zl-cs-dialog,
  .zl-code-skeleton,
  .zl-code-skeleton * {
    transition-duration: 0.01ms !important;
    animation-duration: 0.01ms !important;
    animation: none !important;
  }
  .zl-cs-dialog {
    transform: none;
  }
}
`;
  document.head.appendChild(style);

  // ---------- DOM Construction ----------
  const modal = document.createElement('div');
  modal.id = 'zl-code-search';
  modal.hidden = true;
  modal.innerHTML = `
    <div class="zl-cs-dialog" data-role="dialog" role="dialog" aria-modal="true" aria-label="Search workspace code">
      <div class="zl-cs-hdr" data-role="hdr">
        <span class="zl-cs-ico" aria-hidden="true">${ICO.search}</span>
        <input class="zl-cs-input" data-role="input" type="text" role="combobox" aria-label="Search workspace code" aria-autocomplete="list" aria-expanded="true" aria-controls="zl-cs-results-list" placeholder="Search code across workspace…" autocomplete="off" spellcheck="false">
        <button type="button" class="zl-cs-icon-btn" data-act="clear" aria-label="Clear search" title="Clear search" hidden>${ICO.close}</button>
        <div class="zl-cs-toggles">
          <button type="button" class="zl-cs-toggle" data-act="toggle-case" aria-pressed="false" aria-label="Match case" title="Match case (Aa)">Aa</button>
          <button type="button" class="zl-cs-toggle" data-act="toggle-regex" aria-pressed="false" aria-label="Use regular expression" title="Use regular expression (.*)">.*</button>
        </div>
        <button type="button" class="zl-cs-icon-btn" data-act="close" aria-label="Close code search" title="Close (Esc)">${ICO.close}</button>
      </div>
      <div class="zl-cs-filters">
        <div class="zl-cs-pills" data-role="lang-pills" role="group" aria-label="Filter by language"></div>
        <div class="zl-cs-domain-wrap">
          <select class="zl-cs-select" data-role="domain-select" aria-label="Filter by domain"></select>
        </div>
      </div>
      <div class="zl-cs-banner is-offline" data-role="offline-banner" hidden>
        ${ICO.info}
        <span>Static export — searching indexed names, rules &amp; excerpts. Run <code class="zl-cs-cmd">lu floorplan serve</code> for full-text code search.</span>
      </div>
      <div class="zl-cs-banner is-error" data-role="error-banner" role="alert" hidden></div>
      <div class="zl-cs-meta">
        <span data-role="summary" aria-live="polite">Type to search workspace code…</span>
      </div>
      <div class="zl-cs-results" id="zl-cs-results-list" data-role="results" role="listbox" aria-label="Code search results"></div>
      <div class="zl-cs-foot">
        <span>↑↓ navigate · ↵ open · ⇧↵ open &amp; keep search · esc close</span>
        <span>Ctrl+Shift+F</span>
      </div>
    </div>
  `;
  document.body.appendChild(modal);

  const $r = (role) => modal.querySelector(`[data-role="${role}"]`);
  const $a = (act) => modal.querySelector(`[data-act="${act}"]`);

  const elDialog = $r('dialog');
  const elHdr = $r('hdr');
  const elInput = $r('input');
  const elClear = $a('clear');
  const elCaseBtn = $a('toggle-case');
  const elRegexBtn = $a('toggle-regex');
  const elCloseBtn = $a('close');
  const elLangPills = $r('lang-pills');
  const elDomainSelect = $r('domain-select');
  const elOfflineBanner = $r('offline-banner');
  const elErrorBanner = $r('error-banner');
  const elSummary = $r('summary');
  const elResults = $r('results');

  // ---------- State ----------
  const state = {
    open: false,
    query: '',
    caseSensitive: false,
    regex: false,
    lang: '',
    domain: '',
    loading: false,
    error: '',
    results: [],
    flatMatches: [],
    totalMatches: 0,
    filesMatched: 0,
    filesScanned: 0,
    truncated: false,
    activeIdx: -1,
    prevFocus: null,
    debounceTimer: 0,
    abortCtrl: null,
    reqSeq: 0,
    interrupted: false,
    lastSearchedKey: '',
  };

  function currentSearchKey() {
    return JSON.stringify([state.query.trim(), state.caseSensitive, state.regex, state.lang, state.domain, isLiveGrep()]);
  }

  // ---------- Rendering ----------
  function syncFilterControls() {
    ensureGraphIndex();
    elCaseBtn.setAttribute('aria-pressed', state.caseSensitive ? 'true' : 'false');
    elRegexBtn.setAttribute('aria-pressed', state.regex ? 'true' : 'false');
    elClear.hidden = !state.query.length;
    elOfflineBanner.hidden = isLiveGrep();

    // Language pills
    const activeLow = state.lang.toLowerCase();
    const activeCanon = canonicalLangKey(state.lang);
    elLangPills.innerHTML = langPills.map((pill) => {
      const pressed = pill.value === ''
        ? activeLow === ''
        : (
          pill.value.toLowerCase() === activeLow
          || pill.label.toLowerCase() === activeLow
          || (activeCanon !== '' && canonicalLangKey(pill.value) === activeCanon)
        );
      return `<button type="button" class="zl-cs-pill" data-lang="${hk(pill.value)}" aria-pressed="${pressed ? 'true' : 'false'}">${h(pill.label)}</button>`;
    }).join('');

    // Domain select
    const optsHtml = ['<option value="">All domains</option>']
      .concat(domainOptions.map((d) => `<option value="${hk(d.id)}">${h(d.label)}</option>`));
    if (state.domain && !domainOptions.some((d) => d.id === state.domain)) {
      optsHtml.push(`<option value="${hk(state.domain)}">${h(state.domain)}</option>`);
    }
    elDomainSelect.innerHTML = optsHtml.join('');
    elDomainSelect.value = state.domain || '';
  }

  function renderStatus() {
    if (state.error) {
      elErrorBanner.hidden = false;
      elErrorBanner.innerHTML = `${ICO.info}<span>${h(state.error)}</span>`;
      elHdr.classList.add('is-invalid');
      elInput.setAttribute('aria-invalid', 'true');
      elSummary.textContent = 'Search error — check query syntax.';
      return;
    }
    elErrorBanner.hidden = true;
    elErrorBanner.innerHTML = '';
    elHdr.classList.remove('is-invalid');
    elInput.removeAttribute('aria-invalid');

    const q = state.query.trim();
    if (!q) {
      ensureGraphIndex();
      const totalFiles = (getGraph().files || []).length;
      elSummary.textContent = totalFiles
        ? `Type to search across ${totalFiles.toLocaleString()} indexed files…`
        : 'Type to search workspace code…';
      return;
    }
    if (state.loading) {
      elSummary.textContent = `Searching for "${q}"…`;
      return;
    }
    if (!state.flatMatches.length) {
      elSummary.textContent = `No matches for "${q}"${state.filesScanned ? ` (${state.filesScanned.toLocaleString()} files scanned)` : ''}.`;
      return;
    }
    const mWord = state.totalMatches === 1 ? 'match' : 'matches';
    const fWord = state.filesMatched === 1 ? 'file' : 'files';
    const scanPart = state.filesScanned ? ` · ${state.filesScanned.toLocaleString()} scanned` : '';
    const truncPart = state.truncated ? ' (truncated)' : '';
    elSummary.textContent = `${state.totalMatches.toLocaleString()} ${mWord}${truncPart} in ${state.filesMatched.toLocaleString()} ${fWord}${scanPart}`;
  }

  function rebuildFlatMatches() {
    const flat = [];
    for (let gi = 0; gi < state.results.length; gi += 1) {
      const grp = state.results[gi];
      if (!grp || !Array.isArray(grp.matches)) continue;
      for (let mi = 0; mi < grp.matches.length; mi += 1) {
        const m = grp.matches[mi];
        flat.push({
          path: normalizePath(grp.path),
          name: grp.name || normalizePath(grp.path).split('/').pop() || grp.path,
          language: grp.language || '',
          kind: grp.kind || '',
          line: Math.max(1, Number(m.line) || 1),
          start: typeof m.start === 'number' ? m.start : -1,
          end: typeof m.end === 'number' ? m.end : -1,
          text: String(m.text ?? ''),
          groupIdx: gi,
          matchIdx: mi,
        });
      }
    }
    state.flatMatches = flat;
    if (!flat.length) state.activeIdx = -1;
    else if (state.activeIdx < 0 || state.activeIdx >= flat.length) state.activeIdx = 0;
  }

  function renderResults() {
    renderStatus();
    const q = state.query.trim();
    if (state.error) {
      elResults.innerHTML = `<div class="zl-cs-empty">${h(state.error)}</div>`;
      elInput.removeAttribute('aria-activedescendant');
      return;
    }
    if (!q) {
      elResults.innerHTML = `<div class="zl-cs-empty">Search across COBOL, JCL, copybooks, PL/I, HLASM, and definitions.<br>Use <strong>Aa</strong> for case sensitivity or <strong>.*</strong> for regular expressions.</div>`;
      elInput.removeAttribute('aria-activedescendant');
      return;
    }
    if (state.loading && !state.flatMatches.length) {
      const widths = ['48%', '76%', '62%', '84%', '54%', '70%'];
      const skelRows = widths.map((w) => (
        `<div class="zl-cs-skeleton-row" aria-hidden="true">`
        + `<span class="zl-cs-skeleton-ln"></span>`
        + `<span class="zl-cs-skeleton-bar" style="width:${w}"></span>`
        + `</div>`
      )).join('');
      elResults.innerHTML = `<div class="zl-code-skeleton" role="status" aria-busy="true">`
        + `<div class="zl-cs-skeleton-label">Searching workspace…</div>`
        + skelRows
        + `</div>`;
      elInput.removeAttribute('aria-activedescendant');
      return;
    }
    if (!state.results.length || !state.flatMatches.length) {
      elResults.innerHTML = `<div class="zl-cs-empty">No matches for <strong>${h(q)}</strong>. Try adjusting filters or search terms.</div>`;
      elInput.removeAttribute('aria-activedescendant');
      return;
    }

    let flatIdx = 0;
    const htmlParts = [];
    for (const grp of state.results) {
      if (!grp || !Array.isArray(grp.matches) || !grp.matches.length) continue;
      const path = normalizePath(grp.path);
      const name = grp.name || path.split('/').pop() || path;
      const langLabel = formatLangLabel(grp.language || detectLang(grp.language, grp.kind, path));
      const firstLine = Math.max(1, Number(grp.matches[0].line) || 1);
      const totalInFile = Math.max(grp.matches.length, Number(grp.totalInFile) || grp.matches.length);
      const cntText = totalInFile > grp.matches.length
        ? `${grp.matches.length} / ${totalInFile}`
        : `${totalInFile}`;

      const rowsHtml = [];
      for (const m of grp.matches) {
        const idx = flatIdx;
        flatIdx += 1;
        const ln = Math.max(1, Number(m.line) || 1);
        const isActive = idx === state.activeIdx;
        const snipHtml = renderHighlightedSnippet(m.text, m.start, m.end, grp.language || langLabel);
        rowsHtml.push(
          `<button type="button" class="zl-cs-row${isActive ? ' is-active' : ''}" role="option" id="zl-cs-opt-${idx}" aria-selected="${isActive ? 'true' : 'false'}" data-flat-idx="${idx}" data-path="${hk(path)}" data-line="${ln}">`
          + `<span class="zl-cs-ln">L${ln}</span>`
          + `<span class="zl-cs-snip">${snipHtml}</span>`
          + `</button>`
        );
      }

      htmlParts.push(
        `<section class="zl-cs-group">`
        + `<button type="button" class="zl-cs-file-hdr" data-open-path="${hk(path)}" data-open-line="${firstLine}" title="Open ${hk(path)} at L${firstLine}">`
        + `<span class="zl-cs-file-left">${ICO.file}<span class="zl-cs-file-name">${h(name)}</span><span class="zl-cs-file-path">${h(path)}</span></span>`
        + `<span class="zl-cs-file-right"><span class="zl-cs-lang-badge">${h(langLabel)}</span><span class="zl-cs-cnt-badge">${h(cntText)}</span></span>`
        + `</button>`
        + rowsHtml.join('')
        + `</section>`
      );
    }

    elResults.innerHTML = htmlParts.join('');
    syncActiveRowDom();
  }

  function syncActiveRowDom() {
    if (state.activeIdx < 0 || state.activeIdx >= state.flatMatches.length) {
      elInput.removeAttribute('aria-activedescendant');
      return;
    }
    const activeId = `zl-cs-opt-${state.activeIdx}`;
    elInput.setAttribute('aria-activedescendant', activeId);
    const rows = elResults.querySelectorAll ? [...elResults.querySelectorAll('.zl-cs-row')] : [];
    for (const row of rows) {
      const idx = Number(row.dataset.flatIdx);
      const isActive = idx === state.activeIdx;
      row.classList.toggle('is-active', isActive);
      row.setAttribute('aria-selected', isActive ? 'true' : 'false');
      if (isActive && typeof row.scrollIntoView === 'function') {
        try { row.scrollIntoView({ block: 'nearest' }); } catch {}
      }
    }
  }

  // ---------- Search Execution (Live /api/source/grep + Offline Fallback) ----------
  function abortPendingFetch() {
    if (state.abortCtrl) {
      try { state.abortCtrl.abort(); } catch {}
      state.abortCtrl = null;
    }
  }

  function scheduleSearch(immediate = false) {
    if (state.debounceTimer) {
      clearTimeout(state.debounceTimer);
      state.debounceTimer = 0;
    }
    if (immediate) {
      executeSearch();
      return;
    }
    state.debounceTimer = setTimeout(() => {
      state.debounceTimer = 0;
      executeSearch();
    }, DEBOUNCE_MS);
  }

  async function executeSearch() {
    if (state.debounceTimer) {
      clearTimeout(state.debounceTimer);
      state.debounceTimer = 0;
    }
    abortPendingFetch();
    state.interrupted = false;

    const q = state.query.trim();
    state.lastSearchedKey = currentSearchKey();

    if (!q) {
      state.reqSeq += 1;
      state.loading = false;
      state.error = '';
      state.results = [];
      state.flatMatches = [];
      state.totalMatches = 0;
      state.filesMatched = 0;
      state.filesScanned = (getGraph().files || []).length;
      state.truncated = false;
      state.activeIdx = -1;
      renderResults();
      return;
    }

    if (!isLiveGrep()) {
      state.reqSeq += 1;
      state.loading = false;
      const payload = searchOffline(q, {
        caseSensitive: state.caseSensitive,
        regex: state.regex,
        lang: state.lang,
        domain: state.domain,
        limit: MAX_LIMIT,
      });
      if (payload.error) {
        state.error = payload.error;
        state.results = [];
        state.flatMatches = [];
        state.totalMatches = 0;
        state.filesMatched = 0;
        state.truncated = false;
        state.activeIdx = -1;
      } else {
        state.error = '';
        state.results = payload.results || [];
        state.totalMatches = Number(payload.totalMatches) || 0;
        state.filesMatched = Number(payload.filesMatched) || 0;
        state.filesScanned = Number(payload.filesScanned) || 0;
        state.truncated = Boolean(payload.truncated);
        state.activeIdx = 0;
        rebuildFlatMatches();
      }
      renderResults();
      return;
    }

    // Live server search via GET /api/source/grep
    const seq = ++state.reqSeq;
    const ctrl = typeof AbortController === 'function' ? new AbortController() : null;
    state.abortCtrl = ctrl;
    state.loading = true;
    state.error = '';
    if (!state.flatMatches.length) renderResults();
    else renderStatus();

    const params = new URLSearchParams();
    params.set('q', q);
    params.set('case', state.caseSensitive ? '1' : '0');
    params.set('regex', state.regex ? '1' : '0');
    params.set('lang', state.lang || '');
    params.set('domain', state.domain || '');
    params.set('limit', String(MAX_LIMIT));
    const url = `/api/source/grep?${params.toString()}`;

    const headers = { Accept: 'application/json' };
    const token = window.FLOORPLAN_SERVER && window.FLOORPLAN_SERVER.token;
    if (token) headers['X-Floorplan-Token'] = String(token);

    try {
      const fetchOpts = { method: 'GET', headers, cache: 'no-store' };
      if (ctrl && ctrl.signal) fetchOpts.signal = ctrl.signal;
      const res = await fetch(url, fetchOpts);
      if (seq !== state.reqSeq) return;
      let data = null;
      try {
        data = await res.json();
      } catch {
        data = null;
      }
      if (seq !== state.reqSeq) return;
      state.abortCtrl = null;
      state.loading = false;

      if (!res.ok) {
        state.error = (data && data.error) || `Search failed (HTTP ${res.status})`;
        state.results = [];
        state.flatMatches = [];
        state.totalMatches = 0;
        state.filesMatched = 0;
        state.truncated = false;
        state.activeIdx = -1;
        renderResults();
        return;
      }

      state.error = '';
      state.results = Array.isArray(data && data.results) ? data.results : [];
      state.totalMatches = Number(data && data.totalMatches) || 0;
      state.filesMatched = Number(data && data.filesMatched) || state.results.length;
      state.filesScanned = Number(data && data.filesScanned) || 0;
      state.truncated = Boolean(data && data.truncated);
      state.activeIdx = 0;
      rebuildFlatMatches();
      renderResults();
    } catch (err) {
      if (seq !== state.reqSeq) return;
      if (err && err.name === 'AbortError') return;
      state.abortCtrl = null;
      state.loading = false;
      state.error = (err && err.message) ? `Search request failed: ${err.message}` : 'Search request failed.';
      state.results = [];
      state.flatMatches = [];
      state.totalMatches = 0;
      state.filesMatched = 0;
      state.truncated = false;
      state.activeIdx = -1;
      renderResults();
    }
  }

  // ---------- Result Activation & Navigation ----------
  function activateMatch(idx, keepOpen = false) {
    const item = state.flatMatches[idx];
    if (!item || !item.path) return false;
    openCodeTarget(item.path, item.line, keepOpen);
    return true;
  }

  function openCodeTarget(path, line, keepOpen = false) {
    const norm = normalizePath(path);
    if (!norm) return;
    const q = state.query.trim();
    const ctx = q ? `Search · ${q}` : 'Code search';
    if (!keepOpen) close(false);
    if (typeof window.ZL_OPEN_CODE === 'function') {
      const openOpts = {
        line: Math.max(1, Number(line) || 1),
        query: q,
        context: ctx,
      };
      if (state.caseSensitive) openOpts.caseSensitive = true;
      if (state.regex) openOpts.regex = true;
      window.ZL_OPEN_CODE(norm, openOpts);
    } else if (typeof SC.reveal === 'function') {
      SC.reveal('f:' + norm);
    }
  }

  function moveActive(delta) {
    const len = state.flatMatches.length;
    if (!len) return;
    if (state.activeIdx < 0) state.activeIdx = delta > 0 ? 0 : len - 1;
    else state.activeIdx = (state.activeIdx + delta + len) % len;
    syncActiveRowDom();
  }

  // ---------- Open / Close / Public Lifecycle ----------
  let closeHideTimer = 0;
  let openRaf1 = 0;
  let openRaf2 = 0;

  function prefersReducedMotion() {
    return Boolean(
      typeof window.matchMedia === 'function'
      && window.matchMedia('(prefers-reduced-motion: reduce)')?.matches
    );
  }

  function cancelModalTransition() {
    if (closeHideTimer) {
      clearTimeout(closeHideTimer);
      closeHideTimer = 0;
    }
    if (openRaf1 && typeof cancelAnimationFrame === 'function') {
      cancelAnimationFrame(openRaf1);
    }
    if (openRaf2 && typeof cancelAnimationFrame === 'function') {
      cancelAnimationFrame(openRaf2);
    }
    openRaf1 = 0;
    openRaf2 = 0;
  }

  function finishModalHide() {
    if (closeHideTimer) {
      clearTimeout(closeHideTimer);
      closeHideTimer = 0;
    }
    if (!state.open) modal.hidden = true;
  }

  modal.addEventListener('transitionend', (ev) => {
    if (ev && ev.target && ev.target !== elDialog) return;
    if (ev && ev.propertyName && ev.propertyName !== 'transform') return;
    if (!state.open) finishModalHide();
  });

  function open(initialQuery, opts = {}) {
    ensureGraphIndex();
    const wasOpen = state.open;
    if (opts && opts.triggerEl && typeof opts.triggerEl.focus === 'function') {
      state.prevFocus = opts.triggerEl;
    } else if (!wasOpen && document.activeElement && !modal.contains(document.activeElement)) {
      state.prevFocus = document.activeElement;
    }

    let filtersChanged = false;
    if (opts && typeof opts.lang === 'string') {
      const nextLang = resolveLangOption(opts.lang);
      if (nextLang !== state.lang) {
        state.lang = nextLang;
        filtersChanged = true;
      }
    }
    if (opts && typeof opts.domain === 'string') {
      const nextDom = resolveDomainOption(opts.domain);
      if (nextDom !== state.domain) {
        state.domain = nextDom;
        filtersChanged = true;
      }
    }
    if (opts && typeof opts.regex === 'boolean' && opts.regex !== state.regex) {
      state.regex = opts.regex;
      filtersChanged = true;
    }
    if (opts && typeof opts.caseSensitive === 'boolean' && opts.caseSensitive !== state.caseSensitive) {
      state.caseSensitive = opts.caseSensitive;
      filtersChanged = true;
    }

    let queryProvided = false;
    if (typeof initialQuery === 'string' && initialQuery.trim().length > 0) {
      state.query = initialQuery;
      queryProvided = true;
    }

    cancelModalTransition();
    state.open = true;
    const shouldAnimateOpen = !wasOpen
      && !prefersReducedMotion()
      && typeof getComputedStyle === 'function'
      && typeof requestAnimationFrame === 'function';
    if (shouldAnimateOpen) {
      modal.classList.remove('is-open');
      modal.hidden = false;
      openRaf1 = requestAnimationFrame(() => {
        openRaf1 = 0;
        openRaf2 = requestAnimationFrame(() => {
          openRaf2 = 0;
          if (state.open) modal.classList.add('is-open');
        });
      });
    } else {
      modal.hidden = false;
      modal.classList.add('is-open');
    }
    elInput.value = state.query;
    syncFilterControls();

    const needsSearch = queryProvided
      || filtersChanged
      || state.interrupted
      || (state.query.trim().length > 0 && state.lastSearchedKey !== currentSearchKey());

    if (needsSearch) {
      scheduleSearch(true);
    } else {
      renderResults();
    }

    if (typeof elInput.focus === 'function') {
      try { elInput.focus(); } catch {}
    }
    if (state.query && typeof elInput.select === 'function') {
      try { elInput.select(); } catch {}
    }
  }

  function close(restoreFocus = true) {
    if (!state.open) return;
    if (state.debounceTimer) {
      clearTimeout(state.debounceTimer);
      state.debounceTimer = 0;
    }
    if (state.loading) {
      state.interrupted = true;
      state.loading = false;
    }
    abortPendingFetch();
    cancelModalTransition();
    state.open = false;
    modal.classList.remove('is-open');
    const shouldAnimateClose = !prefersReducedMotion()
      && typeof getComputedStyle === 'function'
      && !modal.hidden;
    if (shouldAnimateClose) {
      closeHideTimer = setTimeout(finishModalHide, 220);
    } else {
      modal.hidden = true;
    }
    const prev = state.prevFocus;
    state.prevFocus = null;
    if (restoreFocus && prev && prev.isConnected && typeof prev.focus === 'function') {
      try { prev.focus(); } catch {}
    }
  }

  function isOpen() {
    return Boolean(state.open);
  }

  // ---------- Keyboard Handling & Focus Trap ----------
  const handledEvents = new WeakSet();

  function getFocusableElements() {
    if (!elDialog || typeof elDialog.querySelectorAll !== 'function') return [];
    const list = [...elDialog.querySelectorAll(
      'input:not([disabled]):not([hidden]), select:not([disabled]):not([hidden]), button:not([disabled]):not([hidden]), [tabindex]:not([tabindex="-1"]):not([hidden])'
    )];
    return list.filter((el) => !el.hidden && el.offsetParent !== null);
  }

  function handleKeydown(e) {
    if (!e) return false;
    if (handledEvents.has(e)) return true;

    const key = String(e.key || '');
    const lower = key.toLowerCase();
    const mod = Boolean(e.ctrlKey || e.metaKey);

    // Global shortcut: Ctrl/Cmd+Shift+F opens or focuses workspace code search
    if (mod && e.shiftKey && !e.altKey && lower === 'f') {
      e.preventDefault?.();
      e.stopImmediatePropagation?.();
      handledEvents.add(e);
      if (state.open) {
        try { elInput.focus(); } catch {}
        if (state.query && typeof elInput.select === 'function') {
          try { elInput.select(); } catch {}
        }
      } else {
        open();
      }
      return true;
    }

    if (!state.open) return false;
    if (e.isComposing || e.keyCode === 229) return false;

    // Allow Ctrl/Cmd+K Quick Jump to cleanly take over
    if (mod && !e.shiftKey && !e.altKey && lower === 'k') {
      close(false);
      return false;
    }

    if (key === 'Escape') {
      e.preventDefault?.();
      e.stopImmediatePropagation?.();
      handledEvents.add(e);
      close(true);
      return true;
    }

    if (key === 'Tab') {
      const focusables = getFocusableElements();
      if (focusables.length) {
        e.preventDefault?.();
        e.stopImmediatePropagation?.();
        handledEvents.add(e);
        const curIdx = focusables.indexOf(document.activeElement);
        let nextIdx;
        if (curIdx < 0) nextIdx = e.shiftKey ? focusables.length - 1 : 0;
        else nextIdx = (curIdx + (e.shiftKey ? -1 : 1) + focusables.length) % focusables.length;
        try { focusables[nextIdx].focus(); } catch {}
        return true;
      }
      return false;
    }

    const active = document.activeElement;
    const inSelect = active === elDomainSelect || (active && active.tagName === 'SELECT');

    if ((key === 'ArrowDown' || key === 'ArrowUp') && !inSelect) {
      e.preventDefault?.();
      e.stopImmediatePropagation?.();
      handledEvents.add(e);
      moveActive(key === 'ArrowDown' ? 1 : -1);
      return true;
    }

    if (key === 'Enter' && !inSelect) {
      const isControlBtn = active && active.tagName === 'BUTTON'
        && !active.classList?.contains('zl-cs-row')
        && !active.classList?.contains('zl-cs-file-hdr');
      if (isControlBtn) return false;

      e.preventDefault?.();
      e.stopImmediatePropagation?.();
      handledEvents.add(e);

      if (state.debounceTimer) {
        executeSearch();
        return true;
      }
      if (active && active.classList?.contains('zl-cs-file-hdr') && active.dataset?.openPath) {
        openCodeTarget(active.dataset.openPath, Number(active.dataset.openLine) || 1, Boolean(e.shiftKey));
        return true;
      }
      if (state.activeIdx >= 0 && state.flatMatches[state.activeIdx]) {
        activateMatch(state.activeIdx, Boolean(e.shiftKey));
      }
      return true;
    }

    // Isolate single-key map/shell hotkeys while modal is open
    if (!mod && !e.altKey) {
      handledEvents.add(e);
      return true;
    }
    return false;
  }

  // ---------- Event Wiring (Zero inline handlers, strict CSP) ----------
  elInput.addEventListener('input', () => {
    state.query = elInput.value;
    elClear.hidden = !state.query.length;
    scheduleSearch(false);
  });

  elClear.addEventListener('click', () => {
    state.query = '';
    elInput.value = '';
    elClear.hidden = true;
    scheduleSearch(true);
    try { elInput.focus(); } catch {}
  });

  elCaseBtn.addEventListener('click', () => {
    state.caseSensitive = !state.caseSensitive;
    elCaseBtn.setAttribute('aria-pressed', state.caseSensitive ? 'true' : 'false');
    scheduleSearch(true);
    try { elInput.focus(); } catch {}
  });

  elRegexBtn.addEventListener('click', () => {
    state.regex = !state.regex;
    elRegexBtn.setAttribute('aria-pressed', state.regex ? 'true' : 'false');
    scheduleSearch(true);
    try { elInput.focus(); } catch {}
  });

  elCloseBtn.addEventListener('click', () => close(true));

  elLangPills.addEventListener('click', (e) => {
    const btn = e.target && typeof e.target.closest === 'function' ? e.target.closest('[data-lang]') : null;
    if (!btn) return;
    state.lang = btn.dataset.lang || '';
    syncFilterControls();
    scheduleSearch(true);
    try { elInput.focus(); } catch {}
  });

  elDomainSelect.addEventListener('change', () => {
    state.domain = elDomainSelect.value || '';
    scheduleSearch(true);
  });

  elResults.addEventListener('click', (e) => {
    const row = e.target && typeof e.target.closest === 'function' ? e.target.closest('.zl-cs-row') : null;
    if (row && row.dataset && row.dataset.flatIdx !== undefined) {
      const idx = Number(row.dataset.flatIdx);
      if (Number.isFinite(idx) && idx >= 0) {
        state.activeIdx = idx;
        activateMatch(idx, Boolean(e.shiftKey));
      }
      return;
    }
    const hdr = e.target && typeof e.target.closest === 'function' ? e.target.closest('.zl-cs-file-hdr') : null;
    if (hdr && hdr.dataset && hdr.dataset.openPath) {
      openCodeTarget(hdr.dataset.openPath, Number(hdr.dataset.openLine) || 1, Boolean(e.shiftKey));
    }
  });

  modal.addEventListener('click', (e) => {
    if (e.target === modal) close(true);
  });

  // Bubble-phase guard so keys inside modal inputs never reach map hotkeys
  modal.addEventListener('keydown', (e) => {
    if (state.open) e.stopPropagation?.();
  });

  // Capture-phase fallback so Ctrl/Cmd+Shift+F works even in Map-only mode
  window.addEventListener('keydown', (e) => {
    handleKeydown(e);
  }, true);

  // ---------- Public Global API ----------
  window.ZL_OPEN_CODE_SEARCH = (initialQuery, opts) => open(initialQuery, opts || {});
  window.ZL_CODE_SEARCH = Object.freeze({
    open: (initialQuery, opts) => open(initialQuery, opts || {}),
    close,
    isOpen,
    handleKeydown,
    _internal: Object.freeze({
      normalizePath,
      detectLang,
      formatLangLabel,
      renderHighlightedSnippet,
      searchOffline,
      rebuildGraphIndex,
      executeSearch,
      getState: () => ({
        open: state.open,
        query: state.query,
        caseSensitive: state.caseSensitive,
        regex: state.regex,
        lang: state.lang,
        domain: state.domain,
        loading: state.loading,
        error: state.error,
        totalMatches: state.totalMatches,
        filesMatched: state.filesMatched,
        filesScanned: state.filesScanned,
        truncated: state.truncated,
        activeIdx: state.activeIdx,
        flatCount: state.flatMatches.length,
        resultsCount: state.results.length,
      }),
      getFilters: () => {
        ensureGraphIndex();
        return { langPills: [...langPills], domainOptions: [...domainOptions] };
      },
    }),
  });
})();
