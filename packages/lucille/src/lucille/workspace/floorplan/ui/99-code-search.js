// lucille: Workspace-wide Code Search modal (Ctrl/Cmd+Shift+F).
// Always bundled across live server mode, default codeViewer=false mode, and static HTML exports.
// Talks to live server via GET /api/source/grep when window.FLOORPLAN_SERVER?.sourceGrep === true,
// and falls back gracefully to client-side indexed search across G.files, G.rules, G.code,
// G.datasets, G.devres, G.routes, G.screens, and G.flows, navigating cleanly via ZL_OPEN_CODE,
// ZL_CODE_VIEWER.openSplit, ZL_SHELL detail views, or Floorplan.reveal.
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
  const canUseCodeViewer = () => {
    if (window.FLOORPLAN_FEATURES && window.FLOORPLAN_FEATURES.codeViewer === false) {
      return false;
    }
    return typeof window.ZL_OPEN_CODE === 'function';
  };

  const DEBOUNCE_MS = 180;
  const MAX_LIMIT = 200;
  const MAX_PER_FILE = 25;
  const MAX_SELECTION_SEED = 80;
  const MAX_RECENT_SEARCHES = 8;
  const RECENT_STORAGE_KEY = 'zl_code_search_recent_v1';

  // ---------- Pure Helpers (paths, languages, domains, syntax-aware snippets) ----------
  function normalizePath(raw) {
    let p = String(raw || '').trim();
    if (!p) return '';
    if (p.startsWith('f:') || p.startsWith('m:')) p = p.slice(2);
    p = p.replace(/\\/g, '/');
    while (p.startsWith('./')) p = p.slice(2);
    return p;
  }

  function escapeRegexLiteral(s) {
    return String(s ?? '').replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }

  function buildWholeWordPattern(query, isRegex) {
    const inner = isRegex ? String(query) : escapeRegexLiteral(query);
    return `(?<![A-Za-z0-9_])(?:${inner})(?![A-Za-z0-9_])`;
  }

  function detectLang(langHint, kindHint, path) {
    const l = String(langHint || '').trim().toUpperCase();
    const k = String(kindHint || '').trim().toUpperCase();
    const rawPath = String(path || '');
    const dotIdx = rawPath.lastIndexOf('.');
    const ext = dotIdx >= 0 ? rawPath.slice(dotIdx + 1).toLowerCase() : '';

    if (l === 'BMS' || k === 'BMS' || ext === 'bms') return 'BMS';
    if (l === 'MFS' || k === 'MFS' || ext === 'mfs') return 'MFS';
    if (l === 'CSD' || k === 'CSD' || ext === 'csd') return 'CSD';
    if (l === 'DBD' || k === 'DBD' || ext === 'dbd') return 'DBD';
    if (l === 'PSB' || l === 'IMSGEN' || k === 'PSB' || k === 'IMSGEN' || ext === 'psb') return 'PSB';
    if (l === 'DDL' || k === 'DDL' || l === 'SQL' || ext === 'sql' || ext === 'ddl') return 'SQL';
    if (k === 'JOB' || k === 'PROC' || k === 'MEMBER' || l === 'JCL' || ext === 'jcl' || ext === 'proc' || ext === 'prc' || ext === 'cntl') return 'JCL';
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
  const LANG_ORDER = [
    'COBOL',
    'Copybook',
    'JCL',
    'PL/I',
    'HLASM',
    'SQL',
    'BMS',
    'MFS',
    'DBD',
    'PSB',
    'CSD',
    'REXX',
    'Definition',
  ];

  function formatLangLabel(raw) {
    const up = String(raw || '').trim().toUpperCase();
    if (!up || up === 'ALL') return 'All';
    if (up === 'ASSEMBLER' || up === 'ASM' || up === 'HLASM') return 'HLASM';
    if (up === 'PL1' || up === 'PLI' || up === 'PL/I') return 'PL/I';
    if (up === 'DDL' || up === 'SQL') return 'SQL';
    if (up === 'IMSGEN' || up === 'PSB') return 'PSB';
    if (up === 'COPYBOOK') return 'Copybook';
    if (up === 'DEFINITION' || up === 'DEFS') return 'Definition';
    if (LANG_ACRONYMS.has(up)) return up;
    return up.charAt(0) + up.slice(1).toLowerCase();
  }

  function canonicalLangKey(raw) {
    const up = String(raw || '').trim().toUpperCase();
    if (up === 'ASSEMBLER' || up === 'ASM' || up === 'HLASM') return 'HLASM';
    if (up === 'PL1' || up === 'PLI' || up === 'PL/I') return 'PL/I';
    if (up === 'DDL' || up === 'SQL') return 'SQL';
    if (up === 'IMSGEN' || up === 'PSB') return 'PSB';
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

  // ---------- Recent Searches Storage (CSP & sandbox safe) ----------
  let recentMemory = [];
  let sessionTypedPrev = '';

  function getStorageBackend() {
    try {
      if (window.localStorage && typeof window.localStorage.getItem === 'function') {
        return window.localStorage;
      }
    } catch {}
    try {
      if (window.sessionStorage && typeof window.sessionStorage.getItem === 'function') {
        return window.sessionStorage;
      }
    } catch {}
    return null;
  }

  function loadRecentSearches() {
    const store = getStorageBackend();
    if (store) {
      try {
        const raw = store.getItem(RECENT_STORAGE_KEY);
        if (raw) {
          const parsed = JSON.parse(raw);
          if (Array.isArray(parsed)) {
            recentMemory = parsed
              .filter((x) => typeof x === 'string' && x.trim().length > 0)
              .map((x) => x.trim().slice(0, 120))
              .slice(0, MAX_RECENT_SEARCHES);
          }
        }
      } catch {}
    }
    return [...recentMemory];
  }

  function saveRecentSearches(list) {
    recentMemory = list.slice(0, MAX_RECENT_SEARCHES);
    const store = getStorageBackend();
    if (store) {
      try {
        if (recentMemory.length) {
          store.setItem(RECENT_STORAGE_KEY, JSON.stringify(recentMemory));
        } else if (typeof store.removeItem === 'function') {
          store.removeItem(RECENT_STORAGE_KEY);
        } else {
          store.setItem(RECENT_STORAGE_KEY, '[]');
        }
      } catch {}
    }
  }

  function recordRecentSearch(rawQuery, { coalescePrefix = false } = {}) {
    const q = String(rawQuery || '').trim().slice(0, 120);
    if (q.length < 2) return;
    const current = loadRecentSearches();
    let filtered = current.filter((item) => item.toLowerCase() !== q.toLowerCase());
    if (
      coalescePrefix
      && sessionTypedPrev
      && filtered.length
      && filtered[0].toLowerCase() === sessionTypedPrev.toLowerCase()
      && (
        q.toLowerCase().startsWith(sessionTypedPrev.toLowerCase())
        || sessionTypedPrev.toLowerCase().startsWith(q.toLowerCase())
      )
    ) {
      filtered = filtered.slice(1);
    }
    if (coalescePrefix) sessionTypedPrev = q;
    filtered.unshift(q);
    saveRecentSearches(filtered);
  }

  function clearRecentSearches() {
    sessionTypedPrev = '';
    saveRecentSearches([]);
  }

  // ---------- Graph Index (files, languages, domains, dynamic suggestions) ----------
  let cachedGraphRef = null;
  let filesByPath = new Map();
  let filesByMember = new Map();
  let langPills = [];
  let domainOptions = [];
  let fileDomainSets = new Map();

  const KIND_TO_SUBLANG = {
    ddl: { key: 'SQL', value: 'ddl', label: 'SQL' },
    sql: { key: 'SQL', value: 'sql', label: 'SQL' },
    bms: { key: 'BMS', value: 'bms', label: 'BMS' },
    mfs: { key: 'MFS', value: 'mfs', label: 'MFS' },
    dbd: { key: 'DBD', value: 'dbd', label: 'DBD' },
    psb: { key: 'PSB', value: 'psb', label: 'PSB' },
    imsgen: { key: 'PSB', value: 'imsgen', label: 'PSB' },
    csd: { key: 'CSD', value: 'csd', label: 'CSD' },
  };

  function sortLangPillItems(items) {
    return items.sort((a, b) => {
      const ia = LANG_ORDER.indexOf(a.label);
      const ib = LANG_ORDER.indexOf(b.label);
      if (ia >= 0 && ib >= 0) return ia - ib;
      if (ia >= 0) return -1;
      if (ib >= 0) return 1;
      return a.label.localeCompare(b.label);
    });
  }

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
    const addLangPill = (key, value, label) => {
      if (!key || !value || !label) return;
      if (!langMap.has(key)) {
        langMap.set(key, { value, label });
      }
    };

    for (const f of files) {
      if (!f || !f.p) continue;
      const norm = normalizePath(f.p);
      filesByPath.set(norm, f);
      const nameUp = String(f.name || norm.split('/').pop() || '').replace(/\.[^.]+$/, '').toUpperCase();
      if (nameUp && !filesByMember.has(nameUp)) filesByMember.set(nameUp, norm);

      const rawLang = String(f.l || '').trim();
      const rawKind = String(f.kind || '').trim().toLowerCase();
      if (rawLang) {
        addLangPill(canonicalLangKey(rawLang), rawLang, formatLangLabel(rawLang));
      }
      if (rawKind === 'copybook') {
        hasCopybook = true;
      } else if (KIND_TO_SUBLANG[rawKind]) {
        const sub = KIND_TO_SUBLANG[rawKind];
        addLangPill(sub.key, sub.value, sub.label);
      } else {
        const det = detectLang(rawLang, rawKind, norm);
        if (det && det !== 'TEXT' && det !== 'Definition') {
          addLangPill(canonicalLangKey(det), rawLang || det, formatLangLabel(det));
        }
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

    // Also reflect languages present in non-file graph collections (devres, screens, routes)
    // when operating in indexed mode so offline corpora are discoverable via pills.
    if (!isLiveGrep()) {
      for (const dr of G.devres || []) {
        if (!dr) continue;
        const k = String(dr.kind || dr.schema?.kind || '').toLowerCase();
        if (k === 'db2_table' || k === 'ddl' || k === 'db2') addLangPill('SQL', 'ddl', 'SQL');
        else if (k === 'ims_segment' || k === 'dbd' || k === 'ims') addLangPill('DBD', 'dbd', 'DBD');
      }
      for (const sc of G.screens || []) {
        for (const bm of (sc && (sc.bms_maps || sc.maps)) || []) {
          if (!bm) continue;
          if (String(bm.kind || '').toLowerCase() === 'mfs') addLangPill('MFS', 'mfs', 'MFS');
          else addLangPill('BMS', 'bms', 'BMS');
        }
      }
      if (Array.isArray(G.routes) && G.routes.length) {
        addLangPill('CSD', 'csd', 'CSD');
      }
    }

    const collected = [...langMap.values()];
    if (hasCopybook && !collected.some((p) => p.label === 'Copybook')) {
      collected.push({ value: 'copybook', label: 'Copybook' });
    }
    sortLangPillItems(collected);
    langPills = [{ value: '', label: 'All' }, ...collected];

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

  function buildSuggestedSearches() {
    ensureGraphIndex();
    const G = getGraph();
    const out = [];
    const seen = new Set();
    const push = (query, hint) => {
      const q = String(query || '').trim();
      if (!q || q.length > 48) return;
      const key = q.toUpperCase();
      if (seen.has(key)) return;
      seen.add(key);
      out.push({ query: q, hint: String(hint || '') });
    };

    const files = Array.isArray(G.files) ? G.files : [];
    const progFile = files.find((f) => f && String(f.kind || '').toLowerCase() === 'program' && f.name)
      || files.find((f) => f && f.name);
    if (progFile && progFile.name) {
      push(progFile.name, formatLangLabel(progFile.l || progFile.kind || 'Program'));
    }

    // Real transaction ID from G.routes or G.screens
    const firstRoute = Array.isArray(G.routes) ? G.routes.find((r) => r && (r.p || r.tran)) : null;
    if (firstRoute) {
      push(firstRoute.p || firstRoute.tran, 'Transaction');
    } else if (Array.isArray(G.screens)) {
      const scr = G.screens.find((s) => s && (s.url || s.name));
      if (scr) {
        const tranCode = String(scr.url || '').replace(/^(?:TRAN|MAPSET|IMS|MQ)\s+/i, '').trim();
        if (tranCode) push(tranCode, 'Screen');
      }
    }

    // Real dataset name from G.datasets
    const firstDs = Array.isArray(G.datasets) ? G.datasets.find((d) => d && d.name) : null;
    if (firstDs) {
      push(firstDs.name, 'Dataset');
    }

    // Real DB2 table or IMS segment from G.devres
    const firstDr = Array.isArray(G.devres) ? G.devres.find((d) => d && d.name) : null;
    if (firstDr) {
      const isIms = String(firstDr.kind || '').includes('ims') || firstDr.schema?.kind === 'ims';
      push(firstDr.name, isIms ? 'IMS Segment' : 'DB2 Table');
    }

    // Real paragraph/symbol or copybook field
    for (const f of files) {
      if (Array.isArray(f?.s) && f.s.length && Array.isArray(f.s[0]) && f.s[0][0]) {
        push(f.s[0][0], f.s[0][1] ? formatLangLabel(f.s[0][1]) : 'Symbol');
        break;
      }
    }

    // Mainframe statement & directive idioms
    const hasCobolOrPli = files.some((f) => /^(COBOL|PL\/I|PLI|PL1)$/i.test(String(f?.l || '')));
    const hasSql = Boolean(firstDr) || files.some((f) => /^(ddl|sql)$/i.test(String(f?.kind || f?.l || '')));
    const hasCics = Boolean(firstRoute)
      || (Array.isArray(G.screens) && G.screens.length > 0)
      || files.some((f) => /^(bms|csd)$/i.test(String(f?.kind || '')));
    const hasJcl = files.some((f) => /^(JCL)$/i.test(String(f?.l || '')) || /^(job|proc)$/i.test(String(f?.kind || '')));

    if (hasCobolOrPli || hasSql || !files.length) push('EXEC SQL', 'DB2 SQL');
    if (hasCobolOrPli || hasCics || !files.length) push('EXEC CICS', 'CICS API');
    push('CALL', 'Subprogram call');
    if (hasJcl || !files.length) push('DISP=', 'JCL DD');

    return out.slice(0, 10);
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
      if (canonicalLangKey(pill.value) === wantCanon || canonicalLangKey(pill.label) === wantCanon) {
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

  // ---------- Offline / Graph-Indexed Fallback Search ----------
  function compileOfflineMatcher(query, caseSensitive, useRegex, wholeWord = false) {
    if (useRegex || wholeWord) {
      let re;
      try {
        if (useRegex) {
          // Validate user regex directly first so error messages stay clear
          // eslint-disable-next-line no-new
          new RegExp(query, caseSensitive ? '' : 'i');
        }
        const pattern = wholeWord ? buildWholeWordPattern(query, useRegex) : query;
        re = new RegExp(pattern, caseSensitive ? '' : 'i');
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
      const fbL = String(fallbackLang || '').trim();
      const fbK = String(fallbackKind || '').trim();
      const det = detectLang(fl, fk, path);
      const ok = fl.toLowerCase() === wantLow
        || fk.toLowerCase() === wantLow
        || fbL.toLowerCase() === wantLow
        || fbK.toLowerCase() === wantLow
        || det.toLowerCase() === wantLow
        || (wantCanon !== '' && (
          canonicalLangKey(fl) === wantCanon
          || canonicalLangKey(fk) === wantCanon
          || canonicalLangKey(fbL) === wantCanon
          || canonicalLangKey(fbK) === wantCanon
          || canonicalLangKey(det) === wantCanon
        ));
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
    const wholeWord = Boolean(opts.wholeWord);
    const langFilter = String(opts.lang || '').trim();
    const domainFilter = String(opts.domain || '').trim();
    const limit = Math.max(1, Math.min(MAX_LIMIT, Number(opts.limit) || MAX_LIMIT));

    if (!q) {
      return {
        query: '',
        caseSensitive,
        wholeWord,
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

    const matcher = compileOfflineMatcher(q, caseSensitive, useRegex, wholeWord);
    if (matcher.error) {
      return { error: matcher.error, code: 'bad_request' };
    }

    const groups = new Map();
    const seenKeys = new Set();
    const seenSymbolLines = new Set();
    let totalMatches = 0;
    let truncated = false;

    const addHit = (rawPath, line, text, span, fallbackName, fallbackLang, fallbackKind, extra = null) => {
      const path = normalizePath(rawPath);
      if (!path) return false;
      const isSynthetic = Boolean(extra && extra.hasSourceFile === false);
      const fMeta = isSynthetic ? null : (filesByPath.get(path) || null);
      if (!matchesOfflineFilters(fMeta, path, langFilter, domainFilter, fallbackLang, fallbackKind)) return false;
      const ln = Math.max(1, Math.floor(Number(line) || 1));
      const trimmedText = String(text ?? '').slice(0, 240);
      const dedup = `${path}|${ln}|${trimmedText}`;
      if (seenKeys.has(dedup)) return false;
      seenKeys.add(dedup);

      let grp = groups.get(path);
      if (!grp) {
        const name = (fMeta && fMeta.name) || fallbackName || path.split('/').pop() || path;
        const language = (fMeta && fMeta.l) || fallbackLang || detectLang('', (fMeta && fMeta.kind) || fallbackKind, path);
        const kind = (fMeta && fMeta.kind) || fallbackKind || '';
        grp = {
          path,
          name,
          language,
          kind,
          hasSourceFile: isSynthetic ? false : Boolean(fMeta || !path.includes(':')),
          resource: (extra && extra.resource) || null,
          flowId: (extra && extra.flowId) || '',
          mapNodeId: (extra && extra.mapNodeId) || '',
          matches: [],
          totalInFile: 0,
        };
        groups.set(path, grp);
      } else if (extra) {
        if (extra.resource && !grp.resource) grp.resource = extra.resource;
        if (extra.flowId && !grp.flowId) grp.flowId = extra.flowId;
        if (extra.mapNodeId && !grp.mapNodeId) grp.mapNodeId = extra.mapNodeId;
      }

      grp.totalInFile += 1;
      if (totalMatches >= limit) {
        truncated = true;
        return false;
      }
      if (grp.matches.length >= MAX_PER_FILE) {
        truncated = true;
        return false;
      }
      grp.matches.push({
        line: ln,
        start: span ? span.start : 0,
        end: span ? Math.min(trimmedText.length, span.end) : 0,
        text: trimmedText,
      });
      totalMatches += 1;
      return true;
    };

    // 1. G.files (name, path, language, summary/description, symbols)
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
      const descText = String(f.d || f.summary || '');
      if (descText) {
        const descHit = matcher.find(descText);
        if (descHit) addHit(path, 1, descText, descHit);
      }
      if (!nameHit && !pathHit) {
        const langSummary = `${nameStr} [${formatLangLabel(f.l || f.kind || '')}${f.kind ? ' · ' + f.kind : ''}]`;
        const langHit = matcher.find(langSummary);
        if (langHit) addHit(path, 1, langSummary, langHit);
      }
      if (Array.isArray(f.s)) {
        for (const sym of f.s) {
          if (!Array.isArray(sym) || !sym[0]) continue;
          const symName = String(sym[0]);
          const symKind = sym[1] ? `${sym[1]} ` : '';
          const symLine = Number(sym[2]) || 1;
          const text = `${symKind}${symName}`;
          const span = matcher.find(text);
          if (span) {
            seenSymbolLines.add(`${path}|${symLine}|${symName.toUpperCase()}`);
            addHit(path, symLine, text, span);
          }
        }
      }
    }

    // 2. G.rules (business rules, conditions, paragraph/line refs)
    const rulesMap = G.rules || {};
    for (const [ownerRaw, rawEntry] of Object.entries(rulesMap)) {
      const ownerPath = normalizePath(ownerRaw);
      const list = Array.isArray(rawEntry)
        ? rawEntry
        : (rawEntry && Array.isArray(rawEntry.rules) ? rawEntry.rules : []);
      for (const r of list) {
        let text = '';
        let cond = '';
        let line = 1;
        let para = '';
        let member = '';
        if (Array.isArray(r)) {
          text = String(r[0] || '');
          line = Math.max(1, Number(r[2]) || 1);
          para = r[4] ? String(r[4]) : '';
          member = r[5] ? String(r[5]) : '';
          cond = r[6] ? String(r[6]) : '';
        } else if (r && typeof r === 'object') {
          text = String(r.summary || r.rule || r.text || '');
          cond = String(r.condition || r.when || '');
          line = Math.max(1, Number(r.line) || 1);
          para = r.paragraph || r.para ? String(r.paragraph || r.para) : '';
          member = r.member || r.copybook ? String(r.member || r.copybook) : '';
        }
        if (!text && !para && !cond) continue;
        const memberKey = member.replace(/\.[^.]+$/, '').toUpperCase();
        const targetPath = (memberKey && filesByMember.get(memberKey)) || ownerPath;
        const body = cond && !text.includes(cond) ? `${text}${text ? ' — ' : ''}WHEN ${cond}` : text;
        const snippet = para ? `${para}: ${body}` : body;
        const span = matcher.find(snippet);
        if (span) addHit(targetPath, line, snippet, span);
      }
    }

    // 3. G.code (paragraphs, sections, entry points, calls, copybooks, data)
    for (const [srcRaw, entry] of Object.entries(G.code || {})) {
      if (!entry || typeof entry !== 'object') continue;
      const srcPath = normalizePath(srcRaw);

      const scanCodeDefs = (items, prefix) => {
        for (const it of Array.isArray(items) ? items : []) {
          const name = String(Array.isArray(it) ? (it[0] || '') : (it?.name || it?.label || ''));
          const ln = Number(Array.isArray(it) ? (Array.isArray(it[1]) ? it[1][0] : it[1]) : (it?.line || it?.lines?.[0])) || 1;
          if (!name) continue;
          if (seenSymbolLines.has(`${srcPath}|${ln}|${name.toUpperCase()}`)) continue;
          const snippet = `${prefix} ${name}`;
          const span = matcher.find(snippet);
          if (span) addHit(srcPath, ln, snippet, span);
        }
      };
      scanCodeDefs(entry.paragraphs, 'PARAGRAPH');
      scanCodeDefs(entry.sections, 'SECTION');
      scanCodeDefs(entry.entryPoints || entry.entry_points || entry.entries, 'ENTRY');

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

    // 4. G.datasets (embedded source excerpts, copybook record fields & PIC clauses, dataset names & CICS file IDs)
    for (const ds of G.datasets || []) {
      if (!ds) continue;
      const dsName = String(ds.name || '').trim();
      const cicsFiles = Array.isArray(ds.cics_files) ? ds.cics_files.filter(Boolean) : [];
      const dsNode = (G.nodes || []).find((n) => n && (n.dataset === dsName || n.label === dsName));
      const dsNodeId = dsNode && dsNode.id ? `n:${dsNode.id}` : '';
      const dsResourceMeta = {
        name: dsName,
        type: cicsFiles.length ? 'CICS' : 'VSAM',
        badge: cicsFiles.length ? `CICS ${cicsFiles.join(', ')}` : String(ds.kind || 'DATASET'),
      };

      let primaryLayoutPath = '';
      for (const lay of ds.layouts || []) {
        if (!lay) continue;
        const src = lay.source || null;
        const explicitSrcPath = normalizePath((src && src.path) || '');
        if (explicitSrcPath && !primaryLayoutPath) primaryLayoutPath = explicitSrcPath;
        const rawLayPath = explicitSrcPath || normalizePath(lay.program || '');
        const hasRepoSource = Boolean(rawLayPath && (filesByPath.has(rawLayPath) || !rawLayPath.includes(':')));
        const targetPath = hasRepoSource ? rawLayPath : `dataset:${dsName || 'record'}`;
        const baseLine = Math.max(1, Number(src && src.line) || 1);
        const matchedSourceLines = [];

        if (src && typeof src.text === 'string' && src.text) {
          const lines = src.text.split(/\r\n|\n|\r/);
          for (let i = 0; i < lines.length; i += 1) {
            const span = matcher.find(lines[i]);
            if (span) {
              matchedSourceLines.push(lines[i].toUpperCase());
              addHit(
                targetPath,
                baseLine + i,
                lines[i],
                span,
                (src.member || dsName || ''),
                'COBOL',
                'copybook',
                hasRepoSource ? null : { hasSourceFile: false, resource: dsResourceMeta, mapNodeId: dsNodeId }
              );
            }
          }
        }

        // Structured copybook record fields & PIC clauses
        for (const rec of lay.records || []) {
          if (!rec) continue;
          for (const vw of rec.views || []) {
            for (const fld of (vw && vw.fields) || []) {
              if (!fld) continue;
              const fName = String(fld.n || fld.name || '').trim();
              if (!fName) continue;
              const fNameUp = fName.toUpperCase();
              if (matchedSourceLines.some((lnTxt) => lnTxt.includes(fNameUp))) continue;
              const lv = fld.lv ? `${String(fld.lv).padStart(2, '0')} ` : '';
              const pic = fld.pic ? ` PIC ${fld.pic}` : '';
              const use = fld.use && String(fld.use).toUpperCase() !== 'DISPLAY' ? ` ${fld.use}` : '';
              const fldText = `${lv}${fName}${pic}${use}`;
              const span = matcher.find(fldText);
              if (span) {
                addHit(
                  targetPath,
                  Number(fld.line) || baseLine,
                  fldText,
                  span,
                  (src && src.member) || rec.name || dsName,
                  'COBOL',
                  'copybook',
                  hasRepoSource ? null : { hasSourceFile: false, resource: dsResourceMeta, mapNodeId: dsNodeId }
                );
              }
            }
          }
        }
      }

      if (dsName) {
        const cicsPart = cicsFiles.length ? ` · CICS FILE ${cicsFiles.join(', ')}` : '';
        const kindPart = ds.kind ? ` [${ds.kind}]` : '';
        const dsHeader = `DATASET ${dsName}${cicsPart}${kindPart}`;
        const span = matcher.find(dsHeader);
        if (span) {
          const hasLayoutSource = Boolean(primaryLayoutPath && filesByPath.has(primaryLayoutPath));
          const targetPath = hasLayoutSource ? primaryLayoutPath : `dataset:${dsName}`;
          addHit(
            targetPath,
            1,
            dsHeader,
            span,
            dsName,
            hasLayoutSource ? 'COBOL' : 'Definition',
            hasLayoutSource ? 'copybook' : 'dataset',
            {
              hasSourceFile: hasLayoutSource,
              resource: dsResourceMeta,
              mapNodeId: dsNodeId,
            }
          );
        }
      }
    }

    // 5. G.devres (DB2 tables/columns/SQL types & IMS segments/fields/PSBs + DDL/DBD excerpts)
    for (const dr of G.devres || []) {
      if (!dr) continue;
      const sch = dr.schema || null;
      const rawKind = String(dr.kind || (sch && sch.kind) || 'ddl').toLowerCase();
      const isIms = rawKind === 'ims_segment' || rawKind === 'dbd' || rawKind === 'ims';
      const fallbackLang = isIms ? 'DBD' : 'SQL';
      const fallbackKind = isIms ? 'dbd' : 'ddl';
      const srcFile = normalizePath((sch && sch.source) || dr.file || '');
      const hasRepoSource = Boolean(srcFile && (filesByPath.has(srcFile) || !srcFile.includes(':')));
      const targetPath = hasRepoSource ? srcFile : `resource:${rawKind}:${dr.name || 'schema'}`;
      const drResourceMeta = {
        name: String(dr.name || ''),
        type: isIms ? 'IMS' : 'DB2',
        badge: isIms ? 'IMS SEGMENT' : 'DB2 TABLE',
      };
      const drNodeId = dr.name ? `n:dr.${dr.kind || rawKind}.${dr.name}` : '';
      const extraMeta = hasRepoSource ? null : { hasSourceFile: false, resource: drResourceMeta, mapNodeId: drNodeId };

      const matchedSchemaLines = [];
      let schemaHitCount = 0;
      if (sch && typeof sch.text === 'string' && sch.text) {
        const lines = sch.text.split(/\r\n|\n|\r/);
        for (let i = 0; i < lines.length; i += 1) {
          const span = matcher.find(lines[i]);
          if (span) {
            matchedSchemaLines.push(lines[i].toUpperCase());
            schemaHitCount += 1;
            addHit(targetPath, 1 + i, lines[i], span, dr.name || '', 'definition', dr.kind || fallbackKind, extraMeta);
          }
        }
      }

      // Structured DB2 columns & SQL types
      for (const col of (sch && sch.columns) || []) {
        if (!col || !col.n) continue;
        const colUp = String(col.n).toUpperCase();
        if (matchedSchemaLines.some((lnTxt) => lnTxt.includes(colUp))) continue;
        const colText = `${dr.name ? dr.name + '.' : ''}${col.n} ${col.type || ''}${col.nullable === false ? ' NOT NULL' : ''}${col.pk ? ' PRIMARY KEY' : ''}`.trim();
        const span = matcher.find(colText);
        if (span) {
          schemaHitCount += 1;
          addHit(targetPath, Number(col.pos) || 1, colText, span, dr.name || '', fallbackLang, fallbackKind, extraMeta);
        }
      }

      // Structured IMS segment fields & PSB views
      for (const fld of (sch && sch.fields) || []) {
        if (!fld || !fld.n) continue;
        const fldUp = String(fld.n).toUpperCase();
        if (matchedSchemaLines.some((lnTxt) => lnTxt.includes(fldUp))) continue;
        const fldText = `FIELD NAME=${fld.n},BYTES=${fld.len || 0},START=${Number(fld.off || 0) + 1},TYPE=${fld.type || 'C'}${fld.key ? ',SEQ' : ''}`;
        const span = matcher.find(fldText);
        if (span) {
          schemaHitCount += 1;
          addHit(targetPath, 1, fldText, span, dr.name || '', fallbackLang, fallbackKind, extraMeta);
        }
      }
      for (const pv of (sch && sch.psbs) || []) {
        if (!pv || !pv.psb) continue;
        const pvText = `PSB ${pv.psb}${pv.dbd ? ' DBD=' + pv.dbd : ''}${pv.procopt ? ' PROCOPT=' + pv.procopt : ''} → ${dr.name || ''}`;
        const span = matcher.find(pvText);
        if (span) {
          schemaHitCount += 1;
          addHit(targetPath, 1, pvText, span, dr.name || '', 'PSB', 'psb', extraMeta);
        }
      }

      if (dr.name && schemaHitCount === 0) {
        const prefix = isIms ? `IMS SEGMENT ${dr.name}${sch?.database ? ' (DBD ' + sch.database + ')' : ''}` : `DB2 TABLE ${dr.name}`;
        const hdr = dr.summary ? `${prefix} — ${dr.summary}` : prefix;
        const span = matcher.find(hdr);
        if (span) {
          addHit(targetPath, 1, hdr, span, dr.name, fallbackLang, fallbackKind, extraMeta);
        }
      }
    }

    // 6. G.routes (CICS/IMS/MQ transactions, target programs, descriptions)
    for (const r of G.routes || []) {
      if (!r) continue;
      const code = String(r.p || r.tran || r.id || '').trim();
      const prog = normalizePath(r.f || r.program || r.file || '');
      const kind = String(r.m || r.kind || 'TRAN').trim().toUpperCase();
      const descParts = [r.name, r.d || r.summary].filter((x) => x && String(x).trim() && String(x).trim() !== code);
      const text = `${kind} ${code}${prog ? ' → ' + prog : ''}${descParts.length ? ' — ' + descParts.join(' · ') : ''}`.trim();
      if (!text) continue;
      const span = matcher.find(text);
      if (!span) continue;
      const hasProg = Boolean(prog && (filesByPath.has(prog) || !prog.includes(':')));
      const targetPath = hasProg ? prog : `route:${code || 'tran'}`;
      addHit(
        targetPath,
        Number(r.l || r.line) || 1,
        text,
        span,
        code || prog,
        hasProg ? '' : 'CSD',
        hasProg ? '' : 'csd',
        hasProg ? null : { hasSourceFile: false, flowId: code ? `tran.${code}` : '' }
      );
    }

    // 7. G.screens (BMS/MFS screen names, mapsets, fields & titles)
    for (const s of G.screens || []) {
      if (!s) continue;
      const progFile = normalizePath(s.file || '');
      const maps = Array.isArray(s.bms_maps) ? s.bms_maps : (Array.isArray(s.maps) ? s.maps : []);
      const firstMapFile = normalizePath((maps[0] && maps[0].file) || '');
      const scrTarget = firstMapFile || progFile || `screen:${s.id || s.name || 'view'}`;
      const scrHasSource = Boolean((firstMapFile || progFile) && !scrTarget.includes(':'));
      const scrKind = maps[0]?.kind === 'mfs' || (Array.isArray(s.tags) && s.tags.includes('MFS')) ? 'mfs' : 'bms';
      const scrLang = scrKind === 'mfs' ? 'MFS' : 'BMS';

      const scrSummary = [s.url, s.name, s.summary || s.d].filter(Boolean).join(' — ');
      if (scrSummary) {
        const span = matcher.find(scrSummary);
        if (span) {
          addHit(
            scrTarget,
            1,
            scrSummary,
            span,
            s.name || s.url || '',
            scrLang,
            scrKind,
            scrHasSource ? null : { hasSourceFile: false, flowId: s.journey || '' }
          );
        }
      }

      for (const bm of maps) {
        if (!bm) continue;
        const mKind = String(bm.kind || 'bms').toLowerCase() === 'mfs' ? 'mfs' : 'bms';
        const mLang = mKind === 'mfs' ? 'MFS' : 'BMS';
        const bmPath = normalizePath(bm.file || progFile || `screen:${bm.mapset || bm.map || 'map'}`);
        const bmHasSource = Boolean(!bmPath.includes(':'));
        const bmExtra = bmHasSource ? null : { hasSourceFile: false, flowId: s.journey || '' };
        const mapHdr = `${mLang} MAPSET ${bm.mapset || ''}${bm.map ? ' MAP ' + bm.map : ''}`.trim();
        const hdrSpan = matcher.find(mapHdr);
        if (hdrSpan) {
          addHit(bmPath, 1, mapHdr, hdrSpan, bm.map || bm.mapset || '', mLang, mKind, bmExtra);
        }
        for (const fld of bm.fields || []) {
          if (!fld || (!fld.n && !fld.i)) continue;
          const fldText = `${mLang} FIELD ${fld.n || ''}${fld.i ? ` "${fld.i}"` : ''}${fld.r ? ` POS=(${fld.r},${fld.c || 1})` : ''}`.trim();
          const fldSpan = matcher.find(fldText);
          if (fldSpan) {
            addHit(bmPath, Number(fld.r) || 1, fldText, fldSpan, bm.map || bm.mapset || '', mLang, mKind, bmExtra);
          }
        }
      }
    }

    // 8. G.flows & G.more_flows (batch jobs, steps, online journeys)
    const seenFlowIds = new Set();
    for (const fl of [...(G.flows || []), ...(G.more_flows || [])]) {
      if (!fl || !fl.id || seenFlowIds.has(fl.id)) continue;
      seenFlowIds.add(fl.id);
      const firstFileStep = (fl.steps || []).find((st) => st && typeof st.ref === 'string' && st.ref.startsWith('f:'));
      const flowFile = normalizePath(fl.about || (firstFileStep ? firstFileStep.ref.slice(2) : ''));
      const hasFlowSource = Boolean(flowFile && !flowFile.includes(':'));
      const flowTarget = hasFlowSource ? flowFile : `flow:${fl.id}`;
      const isBatch = /^(?:all\.)?(?:job|chain|sched)\./.test(String(fl.id));
      const flowLang = isBatch ? 'JCL' : 'COBOL';
      const flowKind = isBatch ? 'job' : 'program';
      const flowExtra = hasFlowSource ? { flowId: fl.id } : { hasSourceFile: false, flowId: fl.id };

      const flowHdr = `${fl.title || fl.id}${fl.description ? ' — ' + fl.description : ''}`;
      const hdrSpan = matcher.find(flowHdr);
      if (hdrSpan) {
        addHit(flowTarget, 1, flowHdr, hdrSpan, fl.title || fl.id, flowLang, flowKind, flowExtra);
      }

      for (const st of fl.steps || []) {
        if (!st) continue;
        const stFile = typeof st.ref === 'string' && st.ref.startsWith('f:') ? normalizePath(st.ref.slice(2)) : flowFile;
        const stHasSource = Boolean(stFile && !stFile.includes(':'));
        const stTarget = stHasSource ? stFile : flowTarget;
        const stText = [st.title || st.label || '', st.note || ''].filter(Boolean).join(' — ');
        if (!stText) continue;
        const stSpan = matcher.find(stText);
        if (stSpan) {
          addHit(
            stTarget,
            Number(st.line) || 1,
            stText,
            stSpan,
            st.title || fl.title || fl.id,
            flowLang,
            flowKind,
            stHasSource ? { flowId: fl.id } : { hasSourceFile: false, flowId: fl.id }
          );
        }
      }
    }

    const results = [...groups.values()].filter((g) => g.matches.length > 0);
    return {
      query: q,
      caseSensitive,
      wholeWord,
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
    clock: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15 15"/></svg>',
    spark: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m12 3 1.9 5.8L20 10.7l-5.8 1.9L12 18.5l-2.2-5.9L4 10.7l6.1-1.9z"/></svg>',
  };

  // ---------- Styles (Catppuccin Frappé + Light Theme, WCAG AA, Top z-index 10050) ----------
  const style = document.createElement('style');
  style.textContent = `
#zl-code-search {
  position: fixed;
  inset: 0;
  z-index: 10050;
  background: var(--scrim, rgba(35, 38, 52, .66));
  display: flex;
  align-items: flex-start;
  justify-content: center;
  padding: min(9vh, 76px) 16px 24px;
  font-family: var(--sans, 'Inter', system-ui, -apple-system, sans-serif);
  color: var(--frappe-text, var(--text, #c6d0f5));
}
#zl-code-search[hidden] { display: none; }

#zl-code-search-modal,
.zl-cs-dialog {
  position: relative;
  z-index: 10050;
  width: min(840px, calc(100vw - 32px));
  max-height: min(82vh, 750px);
  display: flex;
  flex-direction: column;
  background: var(--frappe-mantle, var(--surface, #292c3c));
  border: 1px solid var(--hair-2, rgba(198, 208, 245, .18));
  border-radius: 12px;
  box-shadow: 0 24px 64px rgba(0, 0, 0, .58);
  overflow: hidden;
  min-width: 0;
}
#zl-code-search-modal[hidden] { display: none; }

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
.zl-cs-mode-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 10.5px;
  font-weight: 600;
  background: rgba(239, 159, 118, .15);
  border: 1px solid rgba(239, 159, 118, .35);
  color: var(--frappe-peach, #ef9f76);
  white-space: nowrap;
  cursor: help;
}
.zl-cs-mode-pill[hidden] { display: none; }

.zl-cs-results {
  flex: 1 1 auto;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 6px 8px 10px;
  min-height: 150px;
}

.zl-cs-empty {
  padding: 32px 20px;
  text-align: center;
  color: var(--frappe-subtext0, var(--text-3, #a5adce));
  font-size: 13px;
  line-height: 1.5;
}
.zl-cs-empty strong {
  color: var(--frappe-text, var(--text, #c6d0f5));
}

/* Zero-state guidance (Recent Searches + Suggested Searches) */
.zl-cs-zero {
  padding: 12px 10px 8px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.zl-cs-zero-sec {
  display: flex;
  flex-direction: column;
  gap: 7px;
}
.zl-cs-zero-hdr {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 11px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: .04em;
  color: var(--frappe-subtext0, var(--text-3, #a5adce));
}
.zl-cs-zero-title {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.zl-cs-zero-title svg { width: 12.5px; height: 12.5px; }
.zl-cs-clear-recent {
  border: 0;
  background: transparent;
  color: var(--frappe-subtext0, var(--text-3, #a5adce));
  font: inherit;
  font-size: 11px;
  text-transform: none;
  letter-spacing: 0;
  cursor: pointer;
  padding: 2px 6px;
  border-radius: 4px;
}
.zl-cs-clear-recent:hover {
  color: var(--frappe-text, var(--text, #c6d0f5));
  background: var(--frappe-surface0, var(--raise, #414559));
}
.zl-cs-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.zl-cs-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border-radius: 7px;
  border: 1px solid var(--hair-2, rgba(198, 208, 245, .16));
  background: var(--frappe-base, var(--bg, #303446));
  color: var(--frappe-text, var(--text, #c6d0f5));
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 12px;
  cursor: pointer;
  max-width: 100%;
}
.zl-cs-chip:hover {
  border-color: var(--frappe-lavender, #babbf1);
  background: var(--frappe-surface0, var(--raise, #414559));
}
.zl-cs-chip-hint {
  font-family: var(--sans, 'Inter', system-ui, sans-serif);
  font-size: 10.5px;
  color: var(--frappe-subtext0, var(--text-3, #a5adce));
}
.zl-cs-zero-tip {
  font-size: 12px;
  color: var(--frappe-subtext0, var(--text-3, #a5adce));
  line-height: 1.45;
  padding-top: 2px;
}
.zl-cs-zero-tip strong {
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
  box-sizing: border-box;
  display: flex;
  align-items: center;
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
.zl-cs-row-actions {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: none;
  opacity: 0;
  transition: opacity .12s ease;
}
.zl-cs-row:hover .zl-cs-row-actions,
.zl-cs-row.is-active .zl-cs-row-actions,
.zl-cs-row:focus-within .zl-cs-row-actions {
  opacity: 1;
}
.zl-cs-mini-btn {
  padding: 1px 6px;
  border-radius: 4px;
  border: 1px solid var(--hair-2, rgba(198, 208, 245, .20));
  background: var(--frappe-mantle, var(--surface, #292c3c));
  color: var(--frappe-subtext1, var(--text-2, #b5bfe2));
  font-family: var(--sans, 'Inter', system-ui, sans-serif);
  font-size: 10.5px;
  font-weight: 600;
  line-height: 1.4;
  cursor: pointer;
}
.zl-cs-mini-btn:hover {
  border-color: var(--frappe-lavender, #babbf1);
  color: var(--frappe-text, var(--text, #c6d0f5));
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
:root[data-theme="light"] .zl-cs-banner.is-offline,
:root[data-theme="light"] .zl-cs-mode-pill {
  background: rgba(180, 83, 9, .10);
  color: #92400e;
  border-color: rgba(180, 83, 9, .28);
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
  #zl-code-search-modal,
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
  .zl-cs-row-actions { opacity: 1; }
  .zl-cs-foot {
    flex-wrap: wrap;
    font-size: 10.5px;
    padding: 8px 10px;
  }
}
`;
  document.head.appendChild(style);

  // ---------- DOM Construction ----------
  const modal = document.createElement('div');
  modal.id = 'zl-code-search';
  modal.hidden = true;
  modal.innerHTML = `
    <div id="zl-code-search-modal" class="zl-cs-dialog" data-role="dialog" role="dialog" aria-modal="true" aria-label="Search workspace code">
      <div class="zl-cs-hdr" data-role="hdr">
        <span class="zl-cs-ico" aria-hidden="true">${ICO.search}</span>
        <input class="zl-cs-input" data-role="input" type="text" role="combobox" aria-label="Search workspace code" aria-autocomplete="list" aria-expanded="true" aria-controls="zl-cs-results-list" placeholder="Search code, symbols, datasets, SQL, screens &amp; flows…" autocomplete="off" spellcheck="false">
        <button type="button" class="zl-cs-icon-btn" data-act="clear" aria-label="Clear search" title="Clear search" hidden>${ICO.close}</button>
        <div class="zl-cs-toggles">
          <button type="button" class="zl-cs-toggle" data-act="toggle-case" aria-pressed="false" aria-label="Match case" title="Match case (Aa)">Aa</button>
          <button type="button" class="zl-cs-toggle" data-act="toggle-word" aria-pressed="false" aria-label="Match whole word" title="Match whole word (ab)">ab</button>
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
        <span>Indexed graph mode — searching programs, rules, copybook layouts, DB2/IMS schemas, screens &amp; flows. Run <code class="zl-cs-cmd">lu floorplan serve --code-viewer</code> for full line-by-line source grep.</span>
      </div>
      <div class="zl-cs-banner is-error" data-role="error-banner" role="alert" hidden></div>
      <div class="zl-cs-meta">
        <span data-role="summary" aria-live="polite">Type to search workspace code…</span>
        <span class="zl-cs-mode-pill" data-role="mode-pill" title="Searching indexed workspace graph (programs, rules, datasets, DB2/IMS schemas, transactions, screens, flows). Run 'lu floorplan serve --code-viewer' to enable full line-by-line live source grep." hidden>Indexed graph search</span>
      </div>
      <div class="zl-cs-results" id="zl-cs-results-list" data-role="results" role="listbox" aria-label="Code search results"></div>
      <div class="zl-cs-foot">
        <span data-role="foot-hint">↑↓ navigate · ↵ open · ⇧↵ split / keep open · esc close</span>
        <span>Ctrl+Shift+F</span>
      </div>
    </div>
  `;
  document.body.appendChild(modal);

  const $r = (role) => modal.querySelector(`[data-role="${role}"]`);
  const $a = (act) => modal.querySelector(`[data-act="${act}"]`);

  const elDialog = $r('dialog');
  if (elDialog) {
    elDialog.setAttribute('id', 'zl-code-search-modal');
    elDialog.hidden = true;
  }
  const elHdr = $r('hdr');
  const elInput = $r('input');
  const elClear = $a('clear');
  const elCaseBtn = $a('toggle-case');
  const elWordBtn = $a('toggle-word');
  const elRegexBtn = $a('toggle-regex');
  const elCloseBtn = $a('close');
  const elLangPills = $r('lang-pills');
  const elDomainSelect = $r('domain-select');
  const elOfflineBanner = $r('offline-banner');
  const elErrorBanner = $r('error-banner');
  const elSummary = $r('summary');
  const elModePill = $r('mode-pill');
  const elResults = $r('results');
  const elFootHint = $r('foot-hint');

  // ---------- State ----------
  const state = {
    open: false,
    query: '',
    caseSensitive: false,
    wholeWord: false,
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
    return JSON.stringify([
      state.query.trim(),
      state.caseSensitive,
      state.wholeWord,
      state.regex,
      state.lang,
      state.domain,
      isLiveGrep(),
    ]);
  }

  function effectiveLangPills() {
    ensureGraphIndex();
    const byCanon = new Map();
    for (const pill of langPills) {
      const key = pill.value ? canonicalLangKey(pill.label) : 'ALL';
      byCanon.set(key, pill);
    }
    for (const grp of state.results || []) {
      if (!grp) continue;
      const raw = String(grp.language || grp.kind || '').trim();
      if (!raw) continue;
      const label = formatLangLabel(raw);
      const canon = canonicalLangKey(label);
      if (canon && !byCanon.has(canon)) {
        byCanon.set(canon, { value: raw, label });
      }
    }
    if (state.lang) {
      const label = formatLangLabel(state.lang);
      const canon = canonicalLangKey(label);
      if (canon && !byCanon.has(canon)) {
        byCanon.set(canon, { value: state.lang, label });
      }
    }
    const allPill = byCanon.get('ALL') || { value: '', label: 'All' };
    const rest = [...byCanon.entries()]
      .filter(([k]) => k !== 'ALL')
      .map(([, v]) => v);
    sortLangPillItems(rest);
    return [allPill, ...rest];
  }

  // ---------- Rendering ----------
  function syncFilterControls() {
    ensureGraphIndex();
    const live = isLiveGrep();
    elCaseBtn.setAttribute('aria-pressed', state.caseSensitive ? 'true' : 'false');
    if (elWordBtn) elWordBtn.setAttribute('aria-pressed', state.wholeWord ? 'true' : 'false');
    elRegexBtn.setAttribute('aria-pressed', state.regex ? 'true' : 'false');
    elClear.hidden = !state.query.length;
    elOfflineBanner.hidden = live;
    if (elModePill) elModePill.hidden = live;
    if (elFootHint) {
      elFootHint.textContent = canUseCodeViewer()
        ? '↑↓ navigate · ↵ open · ⇧↵ split / keep open · esc close'
        : '↑↓ navigate · ↵ inspect detail · esc close';
    }

    // Language pills
    const pills = effectiveLangPills();
    const activeLow = state.lang.toLowerCase();
    const activeCanon = canonicalLangKey(state.lang);
    elLangPills.innerHTML = pills.map((pill) => {
      const pressed = pill.value === ''
        ? activeLow === ''
        : (
          pill.value.toLowerCase() === activeLow
          || pill.label.toLowerCase() === activeLow
          || (activeCanon !== '' && (
            canonicalLangKey(pill.value) === activeCanon
            || canonicalLangKey(pill.label) === activeCanon
          ))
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
    if (elModePill) elModePill.hidden = isLiveGrep();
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

  function renderZeroStateHtml() {
    const recents = loadRecentSearches();
    const suggestions = buildSuggestedSearches();
    const sections = [];

    if (recents.length) {
      const recentChips = recents.map((q) => (
        `<button type="button" class="zl-cs-chip" data-cs-query="${hk(q)}" title="Search for ${hk(q)}">${h(q)}</button>`
      )).join('');
      sections.push(
        `<div class="zl-cs-zero-sec" data-role="recent-section">`
        + `<div class="zl-cs-zero-hdr"><span class="zl-cs-zero-title">${ICO.clock}<span>Recent Searches</span></span>`
        + `<button type="button" class="zl-cs-clear-recent" data-cs-act="clear-recent" aria-label="Clear recent searches">Clear</button></div>`
        + `<div class="zl-cs-chips">${recentChips}</div>`
        + `</div>`
      );
    }

    if (suggestions.length) {
      const sugChips = suggestions.map((item) => (
        `<button type="button" class="zl-cs-chip" data-cs-query="${hk(item.query)}" title="Try searching ${hk(item.query)}">`
        + `<span>${h(item.query)}</span>`
        + (item.hint ? `<span class="zl-cs-chip-hint">${h(item.hint)}</span>` : '')
        + `</button>`
      )).join('');
      sections.push(
        `<div class="zl-cs-zero-sec" data-role="suggested-section">`
        + `<div class="zl-cs-zero-hdr"><span class="zl-cs-zero-title">${ICO.spark}<span>Suggested Code Searches</span></span></div>`
        + `<div class="zl-cs-chips">${sugChips}</div>`
        + `</div>`
      );
    }

    sections.push(
      `<div class="zl-cs-zero-tip">`
      + `Search across COBOL, copybooks, JCL, PL/I, HLASM, SQL/DDL, BMS/MFS screens, IMS DBD/PSB, CSD, REXX, and datasets. `
      + `Toggle <strong>Aa</strong> for case match, <strong>ab</strong> for whole word, or <strong>.*</strong> for regular expressions.`
      + `</div>`
    );

    return `<div class="zl-cs-zero">${sections.join('')}</div>`;
  }

  function rebuildFlatMatches() {
    const flat = [];
    for (let gi = 0; gi < state.results.length; gi += 1) {
      const grp = state.results[gi];
      if (!grp || !Array.isArray(grp.matches)) continue;
      const normPath = normalizePath(grp.path);
      const hasSourceFile = grp.hasSourceFile !== undefined
        ? Boolean(grp.hasSourceFile)
        : Boolean(filesByPath.has(normPath) || !normPath.includes(':'));
      for (let mi = 0; mi < grp.matches.length; mi += 1) {
        const m = grp.matches[mi];
        flat.push({
          path: normPath,
          name: grp.name || normPath.split('/').pop() || grp.path,
          language: grp.language || '',
          kind: grp.kind || '',
          hasSourceFile,
          resource: grp.resource || null,
          flowId: grp.flowId || '',
          mapNodeId: grp.mapNodeId || '',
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
      elResults.innerHTML = renderZeroStateHtml();
      elInput.removeAttribute('aria-activedescendant');
      return;
    }
    if (state.loading && !state.flatMatches.length) {
      elResults.innerHTML = '<div class="zl-cs-empty">Searching workspace…</div>';
      elInput.removeAttribute('aria-activedescendant');
      return;
    }
    if (!state.results.length || !state.flatMatches.length) {
      elResults.innerHTML = `<div class="zl-cs-empty">No matches for <strong>${h(q)}</strong>. Try adjusting filters or search terms.</div>`;
      elInput.removeAttribute('aria-activedescendant');
      return;
    }

    const cvReady = canUseCodeViewer();
    const canRevealMap = Boolean(
      typeof SC.reveal === 'function'
      || (window.ZL_SHELL && typeof window.ZL_SHELL.openInMap === 'function')
    );

    let flatIdx = 0;
    const htmlParts = [];
    for (const grp of state.results) {
      if (!grp || !Array.isArray(grp.matches) || !grp.matches.length) continue;
      const path = normalizePath(grp.path);
      const hasSourceFile = grp.hasSourceFile !== undefined
        ? Boolean(grp.hasSourceFile)
        : Boolean(filesByPath.has(path) || !path.includes(':'));
      const name = grp.name || path.split('/').pop() || path;
      const langLabel = formatLangLabel(grp.language || detectLang(grp.language, grp.kind, path));
      const firstLine = Math.max(1, Number(grp.matches[0].line) || 1);
      const totalInFile = Math.max(grp.matches.length, Number(grp.totalInFile) || grp.matches.length);
      const cntText = totalInFile > grp.matches.length
        ? `${grp.matches.length} / ${totalInFile}`
        : `${totalInFile}`;
      const displayPath = hasSourceFile ? path : (grp.resource?.badge || grp.kind || 'Indexed entity');

      const rowsHtml = [];
      for (const m of grp.matches) {
        const idx = flatIdx;
        flatIdx += 1;
        const ln = Math.max(1, Number(m.line) || 1);
        const isActive = idx === state.activeIdx;
        const snipHtml = renderHighlightedSnippet(m.text, m.start, m.end, grp.language || langLabel);
        const miniBtns = [];
        if (cvReady && hasSourceFile) {
          miniBtns.push(
            `<button type="button" class="zl-cs-mini-btn" data-cs-act="split" data-flat-idx="${idx}" title="Open in split pane (Shift+Enter)" aria-label="Open line ${ln} in split pane">Split</button>`
          );
        }
        if (canRevealMap && (hasSourceFile || grp.mapNodeId)) {
          miniBtns.push(
            `<button type="button" class="zl-cs-mini-btn" data-cs-act="map" data-flat-idx="${idx}" title="Reveal on architecture map" aria-label="Reveal ${hk(name)} on map">Map</button>`
          );
        }
        const actionsHtml = miniBtns.length
          ? `<span class="zl-cs-row-actions">${miniBtns.join('')}</span>`
          : '';
        rowsHtml.push(
          `<div class="zl-cs-row${isActive ? ' is-active' : ''}" role="option" id="zl-cs-opt-${idx}" aria-selected="${isActive ? 'true' : 'false'}" data-flat-idx="${idx}" data-path="${hk(path)}" data-line="${ln}">`
          + `<span class="zl-cs-ln">L${ln}</span>`
          + `<span class="zl-cs-snip">${snipHtml}</span>`
          + actionsHtml
          + `</div>`
        );
      }

      const hdrTitle = hasSourceFile
        ? `Open ${path} at L${firstLine}`
        : `Inspect ${name}`;
      htmlParts.push(
        `<section class="zl-cs-group">`
        + `<button type="button" class="zl-cs-file-hdr" data-open-path="${hk(path)}" data-open-line="${firstLine}" title="${hk(hdrTitle)}">`
        + `<span class="zl-cs-file-left">${ICO.file}<span class="zl-cs-file-name">${h(name)}</span><span class="zl-cs-file-path">${h(displayPath)}</span></span>`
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
      executeSearch({ fromTyping: false });
      return;
    }
    state.debounceTimer = setTimeout(() => {
      state.debounceTimer = 0;
      executeSearch({ fromTyping: true });
    }, DEBOUNCE_MS);
  }

  async function executeSearch(execOpts = {}) {
    const fromTyping = Boolean(execOpts && execOpts.fromTyping);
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
        wholeWord: state.wholeWord,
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
        recordRecentSearch(q, { coalescePrefix: fromTyping });
      }
      syncFilterControls();
      renderResults();
      return;
    }

    // Validate client regex syntax eagerly when wholeWord wraps a regex query
    if (state.wholeWord && state.regex) {
      try {
        // eslint-disable-next-line no-new
        new RegExp(q, state.caseSensitive ? '' : 'i');
      } catch (err) {
        state.reqSeq += 1;
        state.loading = false;
        state.error = `Invalid regular expression: ${err && err.message ? err.message : String(err)}`;
        state.results = [];
        state.flatMatches = [];
        state.totalMatches = 0;
        state.filesMatched = 0;
        state.truncated = false;
        state.activeIdx = -1;
        renderResults();
        return;
      }
    }

    // Live server search via GET /api/source/grep
    const seq = ++state.reqSeq;
    const ctrl = typeof AbortController === 'function' ? new AbortController() : null;
    state.abortCtrl = ctrl;
    state.loading = true;
    state.error = '';
    renderStatus();

    const effectiveQuery = state.wholeWord ? buildWholeWordPattern(q, state.regex) : q;
    const effectiveRegex = state.regex || state.wholeWord;

    const params = new URLSearchParams();
    params.set('q', effectiveQuery);
    params.set('case', state.caseSensitive ? '1' : '0');
    params.set('regex', effectiveRegex ? '1' : '0');
    if (state.wholeWord) params.set('word', '1');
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
      recordRecentSearch(q, { coalescePrefix: fromTyping });
      syncFilterControls();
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

  // ---------- Result Activation & Graceful Navigation ----------
  function buildCodeOpenOpts(line, extraOpts = {}) {
    const q = state.query.trim();
    const ctx = q ? `Search · ${q}` : 'Code search';
    const openOpts = {
      line: Math.max(1, Number(line) || 1),
      query: q,
      highlight: q,
      context: ctx,
    };
    if (state.caseSensitive) openOpts.caseSensitive = true;
    if (state.regex || state.wholeWord) {
      if (state.wholeWord) openOpts.query = buildWholeWordPattern(q, state.regex);
      openOpts.regex = true;
    }
    return Object.assign(openOpts, extraOpts);
  }

  function resolveShellResourceItem(resourceInfo) {
    const S = window.ZL_SHELL;
    const nameUp = String((resourceInfo && resourceInfo.name) || '').toUpperCase();
    if (S && typeof S.resourceItems === 'function') {
      try {
        const list = S.resourceItems() || [];
        const found = list.find((it) => it && String(it.name || '').toUpperCase() === nameUp);
        if (found) return found;
      } catch {}
    }
    const G = getGraph();
    const ds = (G.datasets || []).find((d) => d && String(d.name || '').toUpperCase() === nameUp) || null;
    if (ds) {
      const rCount = (ds.readers || []).length;
      const wCount = (ds.writers || []).length;
      const kind = String(ds.kind || 'DATASET');
      const node = (G.nodes || []).find((n) => n && n.dataset === ds.name);
      return {
        id: 'n:' + ((node && node.id) || ''),
        name: ds.name,
        type: kind.toUpperCase().includes('DB2') ? 'DB2' : kind.toUpperCase().includes('IMS') ? 'IMS' : (ds.cics_files?.length || kind.toUpperCase().includes('CICS')) ? 'CICS' : 'VSAM',
        badge: ds.cics_files?.length ? `CICS ${ds.cics_files.join(', ')}` : kind,
        layout: '—',
        usage: `${rCount} ${rCount === 1 ? 'reader' : 'readers'} · ${wCount} ${wCount === 1 ? 'writer' : 'writers'}`,
        score: rCount + wCount,
        dataset: ds,
      };
    }
    const dr = (G.devres || []).find((d) => d && String(d.name || '').toUpperCase() === nameUp) || null;
    if (dr) {
      const isDb2 = dr.kind === 'db2_table' || dr.kind === 'ddl' || dr.schema?.kind === 'db2';
      const colCount = dr.schema?.columns?.length || dr.schema?.fields?.length || 0;
      return {
        id: `n:dr.${dr.kind || 'devres'}.${dr.name}`,
        name: dr.name,
        type: isDb2 ? 'DB2' : 'IMS',
        badge: isDb2 ? 'DB2 TABLE' : 'IMS SEGMENT',
        layout: (dr.file || '').split('/').pop() || '—',
        usage: colCount ? `${colCount} fields` : (dr.summary || 'Schema'),
        score: colCount || 1,
        devres: dr,
      };
    }
    return {
      id: '',
      name: (resourceInfo && resourceInfo.name) || '',
      type: (resourceInfo && resourceInfo.type) || 'VSAM',
      badge: (resourceInfo && resourceInfo.badge) || 'RESOURCE',
      layout: '—',
      usage: 'Indexed resource',
      score: 1,
    };
  }

  function navigateWithoutCodeViewer(normPath, item = null) {
    ensureGraphIndex();
    const S = window.ZL_SHELL;
    const fMeta = normPath ? (filesByPath.get(normPath) || null) : null;
    const hasRepoFile = Boolean(
      (item ? item.hasSourceFile !== false : true)
      && normPath
      && (fMeta || !normPath.includes(':'))
    );

    // 1. Dataset / DB2 / IMS match without a repo source file -> Resources detail
    if (!hasRepoFile && item && item.resource) {
      if (S && typeof S.setView === 'function' && typeof S.renderResourceDetail === 'function') {
        const resItem = resolveShellResourceItem(item.resource);
        S.setView('resources');
        S.renderResourceDetail(resItem, S.views && S.views.resources);
        return true;
      }
      if (item.mapNodeId && typeof SC.reveal === 'function') {
        SC.reveal(item.mapNodeId);
        return true;
      }
    }

    // 2. Repo file -> Programs detail via ZL_SHELL
    if (hasRepoFile && S && typeof S.setView === 'function' && typeof S.renderProgramDetail === 'function') {
      S.setView('programs');
      S.renderProgramDetail({
        path: normPath,
        name: (fMeta && fMeta.name) || (item && item.name) || normPath.split('/').pop() || normPath,
        lang: String((fMeta && (fMeta.l || fMeta.kind)) || (item && (item.language || item.kind)) || detectLang('', '', normPath)).toUpperCase(),
        desc: (fMeta && (fMeta.d || fMeta.summary)) || '',
        loc: Number(fMeta && fMeta.loc) || 0,
      }, S.views && S.views.programs);
      return true;
    }

    // 3. Flow / screen / transaction without repo file -> play flow on map if available
    if (!hasRepoFile && item && item.flowId && S && typeof S.playInMap === 'function') {
      S.playInMap(item.flowId);
      return true;
    }

    // 4. Map reveal fallback
    const mapId = hasRepoFile
      ? `f:${normPath}`
      : ((item && item.mapNodeId) || (normPath ? `f:${normPath}` : ''));
    if (mapId) {
      if (S && typeof S.openInMap === 'function' && (!SC.exists || SC.exists(mapId))) {
        S.openInMap(mapId);
        return true;
      }
      if (typeof SC.reveal === 'function') {
        SC.reveal(mapId);
        return true;
      }
    }
    return false;
  }

  function activateMatch(idx, keepOpen = false) {
    const item = state.flatMatches[idx];
    if (!item || !item.path) return false;
    const q = state.query.trim();
    if (q) recordRecentSearch(q);

    // Sourceless resource/flow entities navigate through ZL_SHELL / map even when codeViewer is on
    if (item.hasSourceFile === false) {
      if (!keepOpen) close(false);
      return navigateWithoutCodeViewer(item.path, item);
    }

    openCodeTarget(item.path, item.line, keepOpen, { preferSplit: keepOpen, item });
    return true;
  }

  function openSplitForMatch(idx, keepOpen = false) {
    const item = state.flatMatches[idx];
    if (!item || !item.path || item.hasSourceFile === false) return false;
    const q = state.query.trim();
    if (q) recordRecentSearch(q);
    const norm = normalizePath(item.path);
    if (!norm) return false;
    if (!keepOpen) close(false);

    if (canUseCodeViewer()) {
      const openOpts = buildCodeOpenOpts(item.line);
      const cv = window.ZL_CODE_VIEWER;
      if (cv && typeof cv.openSplit === 'function') {
        if (typeof cv.isOpen === 'function' && !cv.isOpen()) {
          window.ZL_OPEN_CODE(norm, openOpts);
        }
        cv.openSplit(norm, openOpts);
        return true;
      }
      window.ZL_OPEN_CODE(norm, Object.assign({}, openOpts, { split: true }));
      return true;
    }
    return navigateWithoutCodeViewer(norm, item);
  }

  function revealMatchOnMap(idx, keepOpen = false) {
    const item = state.flatMatches[idx];
    if (!item || !item.path) return false;
    const q = state.query.trim();
    if (q) recordRecentSearch(q);
    if (!keepOpen) close(false);
    const targetId = item.hasSourceFile !== false
      ? `f:${normalizePath(item.path)}`
      : (item.mapNodeId || `f:${normalizePath(item.path)}`);
    const S = window.ZL_SHELL;
    if (S && typeof S.openInMap === 'function' && (!SC.exists || SC.exists(targetId))) {
      S.openInMap(targetId);
      return true;
    }
    if (typeof SC.reveal === 'function') {
      SC.reveal(targetId);
      return true;
    }
    return false;
  }

  function openCodeTarget(path, line, keepOpen = false, extra = {}) {
    const norm = normalizePath(path);
    if (!norm) return;
    const q = state.query.trim();
    if (q) recordRecentSearch(q);

    const matchedGroup = !extra.item
      ? (state.results || []).find((g) => g && normalizePath(g.path) === norm)
      : null;
    const itemMeta = extra.item || matchedGroup || null;
    const hasSource = itemMeta && itemMeta.hasSourceFile !== undefined
      ? Boolean(itemMeta.hasSourceFile)
      : Boolean(filesByPath.has(norm) || !norm.includes(':'));

    if (!keepOpen) close(false);

    if (!hasSource) {
      navigateWithoutCodeViewer(norm, itemMeta);
      return;
    }

    if (canUseCodeViewer()) {
      const openOpts = buildCodeOpenOpts(line);
      const cv = window.ZL_CODE_VIEWER;
      if (
        extra.preferSplit
        && cv
        && typeof cv.openSplit === 'function'
        && (typeof cv.isOpen !== 'function' || cv.isOpen())
      ) {
        cv.openSplit(norm, openOpts);
        return;
      }
      window.ZL_OPEN_CODE(norm, openOpts);
      return;
    }

    navigateWithoutCodeViewer(norm, itemMeta);
  }

  function moveActive(delta) {
    const len = state.flatMatches.length;
    if (!len) return;
    if (state.activeIdx < 0) state.activeIdx = delta > 0 ? 0 : len - 1;
    else state.activeIdx = (state.activeIdx + delta + len) % len;
    syncActiveRowDom();
  }

  // ---------- Selection Seed Extraction (Ctrl/Cmd+Shift+F) ----------
  function readSelectedSearchSeed() {
    let raw = '';
    const active = document.activeElement;
    if (
      active
      && (!modal.contains || !modal.contains(active))
      && (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA')
    ) {
      try {
        const s = active.selectionStart;
        const e = active.selectionEnd;
        if (typeof s === 'number' && typeof e === 'number' && e > s && typeof active.value === 'string') {
          raw = active.value.slice(s, e);
        }
      } catch {}
    }
    if (!raw && typeof window.getSelection === 'function') {
      try {
        const sel = window.getSelection();
        if (sel) {
          const anchorInModal = sel.anchorNode && modal.contains && modal.contains(sel.anchorNode);
          if (!anchorInModal && typeof sel.toString === 'function') {
            raw = String(sel.toString() || '');
          }
        }
      } catch {}
    }
    const trimmed = String(raw || '').trim();
    if (!trimmed || /[\r\n]/.test(trimmed)) return '';
    return trimmed.slice(0, MAX_SELECTION_SEED);
  }

  // ---------- Open / Close / Public Lifecycle ----------
  function open(initialQuery, opts = {}) {
    ensureGraphIndex();
    const wasOpen = state.open;
    sessionTypedPrev = '';

    // If #zl-cmd-palette is open, close it cleanly while preserving the underlying focus target
    const cmdPal = document.getElementById('zl-cmd-palette');
    const wasCmdPalOpen = Boolean(cmdPal && !cmdPal.hidden);
    const activeBefore = document.activeElement;
    const focusWasInCmdPal = Boolean(
      wasCmdPalOpen && activeBefore && cmdPal.contains && cmdPal.contains(activeBefore)
    );
    if (wasCmdPalOpen) {
      if (window.ZL_SHELL && typeof window.ZL_SHELL.closeCmdPalette === 'function') {
        const restoreUnderlying = !(opts && opts.triggerEl) && !wasOpen && focusWasInCmdPal;
        try { window.ZL_SHELL.closeCmdPalette(restoreUnderlying); } catch {}
      } else {
        cmdPal.hidden = true;
      }
    }

    if (opts && opts.triggerEl && typeof opts.triggerEl.focus === 'function') {
      state.prevFocus = opts.triggerEl;
    } else if (!wasOpen && document.activeElement && !modal.contains(document.activeElement)) {
      const cand = document.activeElement;
      if (!cand.hidden && (!cand.closest || !cand.closest('[hidden]'))) {
        state.prevFocus = cand;
      }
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
    if (opts && typeof opts.wholeWord === 'boolean' && opts.wholeWord !== state.wholeWord) {
      state.wholeWord = opts.wholeWord;
      filtersChanged = true;
    }
    if (opts && typeof opts.caseSensitive === 'boolean' && opts.caseSensitive !== state.caseSensitive) {
      state.caseSensitive = opts.caseSensitive;
      filtersChanged = true;
    }

    let effectiveInitial = initialQuery;
    if (effectiveInitial === undefined) {
      const selSeed = readSelectedSearchSeed();
      if (selSeed) effectiveInitial = selSeed;
    }

    let queryProvided = false;
    if (typeof effectiveInitial === 'string' && effectiveInitial.trim().length > 0) {
      state.query = effectiveInitial;
      queryProvided = true;
    }

    state.open = true;
    modal.hidden = false;
    if (elDialog) elDialog.hidden = false;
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
    state.open = false;
    modal.hidden = true;
    if (elDialog) elDialog.hidden = true;
    const prev = state.prevFocus;
    state.prevFocus = null;
    if (
      restoreFocus
      && prev
      && prev.isConnected
      && !prev.hidden
      && (!prev.closest || !prev.closest('[hidden]'))
      && typeof prev.focus === 'function'
    ) {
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

    // Global shortcut: Ctrl/Cmd+Shift+F ALWAYS opens or focuses workspace code search
    // (even from inside <input>/<textarea> or over open drawers/modals)
    if (mod && e.shiftKey && !e.altKey && lower === 'f') {
      e.preventDefault?.();
      e.stopImmediatePropagation?.();
      handledEvents.add(e);
      const selSeed = readSelectedSearchSeed();
      if (state.open && !selSeed) {
        try { elInput.focus(); } catch {}
        if (state.query && typeof elInput.select === 'function') {
          try { elInput.select(); } catch {}
        }
      } else {
        open(selSeed || undefined);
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
        executeSearch({ fromTyping: false });
        return true;
      }
      if (active && active.classList?.contains('zl-cs-file-hdr') && active.dataset?.openPath) {
        const keep = Boolean(e.shiftKey);
        openCodeTarget(active.dataset.openPath, Number(active.dataset.openLine) || 1, keep, { preferSplit: keep });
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
    sessionTypedPrev = '';
    scheduleSearch(true);
    try { elInput.focus(); } catch {}
  });

  elCaseBtn.addEventListener('click', () => {
    state.caseSensitive = !state.caseSensitive;
    elCaseBtn.setAttribute('aria-pressed', state.caseSensitive ? 'true' : 'false');
    scheduleSearch(true);
    try { elInput.focus(); } catch {}
  });

  if (elWordBtn) {
    elWordBtn.addEventListener('click', () => {
      state.wholeWord = !state.wholeWord;
      elWordBtn.setAttribute('aria-pressed', state.wholeWord ? 'true' : 'false');
      scheduleSearch(true);
      try { elInput.focus(); } catch {}
    });
  }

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
    const actBtn = e.target && typeof e.target.closest === 'function' ? e.target.closest('[data-cs-act]') : null;
    if (actBtn && actBtn.dataset) {
      const act = actBtn.dataset.csAct;
      if (act === 'clear-recent') {
        clearRecentSearches();
        renderResults();
        try { elInput.focus(); } catch {}
        return;
      }
      const idx = Number(actBtn.dataset.flatIdx);
      if (Number.isFinite(idx) && idx >= 0) {
        state.activeIdx = idx;
        if (act === 'split') {
          openSplitForMatch(idx, Boolean(e.shiftKey));
          return;
        }
        if (act === 'map') {
          revealMatchOnMap(idx, Boolean(e.shiftKey));
          return;
        }
      }
      return;
    }

    const chipBtn = e.target && typeof e.target.closest === 'function' ? e.target.closest('[data-cs-query]') : null;
    if (chipBtn && chipBtn.dataset && chipBtn.dataset.csQuery) {
      state.query = chipBtn.dataset.csQuery;
      elInput.value = state.query;
      elClear.hidden = !state.query.length;
      scheduleSearch(true);
      try { elInput.focus(); } catch {}
      return;
    }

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
      const keep = Boolean(e.shiftKey);
      openCodeTarget(hdr.dataset.openPath, Number(hdr.dataset.openLine) || 1, keep, { preferSplit: keep });
    }
  });

  modal.addEventListener('click', (e) => {
    if (e.target === modal) close(true);
  });

  // Bubble-phase guard so keys inside modal inputs never reach map hotkeys
  modal.addEventListener('keydown', (e) => {
    if (state.open) e.stopPropagation?.();
  });

  // Capture-phase fallback so Ctrl/Cmd+Shift+F works everywhere (including Map-only and codeViewer=false)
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
      buildSuggestedSearches,
      loadRecentSearches,
      clearRecentSearches,
      readSelectedSearchSeed,
      executeSearch,
      getState: () => ({
        open: state.open,
        query: state.query,
        caseSensitive: state.caseSensitive,
        wholeWord: state.wholeWord,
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
        return { langPills: effectiveLangPills(), domainOptions: [...domainOptions] };
      },
    }),
  });
})();
