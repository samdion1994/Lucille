// lucille: COBOL Intelligence UI (ui/99c-cobol-intel.js).
// Implements three interactive COBOL deep-inspection features for the code viewer:
//   1. COBOL Data-Item Hover Definitions (PIC, USAGE, 88-levels, REDEFINES, OCCURS, Copybook origin)
//   2. Intra-Program Paragraph Call Tree Modal (PERFORM / THRU / GO TO / recursion detection)
//   3. Field-Level Data Flow Drawer/Modal (writes/reads/checks/passes, peer chaining, boundaries, code highlights)
// Exposes window.ZL_COBOL_INTEL, window.ZL_OPEN_PARA_TREE, and window.ZL_OPEN_DATAFLOW.
(() => {
  'use strict';

  const SC = typeof window !== 'undefined' ? window.Floorplan : null;

  const MAX_SYMBOL_CACHE = 40;
  const MAX_DATAFLOW_CACHE = 60;
  const HOVER_DWELL_MS = 180;
  const HOVER_LEAVE_GRACE_MS = 160;
  const MAX_TREE_NODES = 1500;
  const MAX_TREE_DEPTH = 32;

  const COBOL_KEYWORDS = new Set([
    'ACCEPT', 'ACCESS', 'ADD', 'ADVANCING', 'AFTER', 'ALL', 'ALPHABETIC', 'ALPHANUMERIC',
    'ALTER', 'ALSO', 'AND', 'ANY', 'ARE', 'AREA', 'AREAS', 'ASCENDING', 'ASSIGN', 'AT',
    'AUTHOR', 'BEFORE', 'BEGINNING', 'BINARY', 'BLANK', 'BLOCK', 'BY', 'CALL', 'CANCEL',
    'CD', 'CF', 'CH', 'CHARACTER', 'CHARACTERS', 'CLASS', 'CLOCK-UNITS', 'CLOSE', 'COBOL',
    'CODE', 'CODE-SET', 'COLLATING', 'COLUMN', 'COMMA', 'COMMON', 'COMMUNICATION', 'COMP',
    'COMP-1', 'COMP-2', 'COMP-3', 'COMP-4', 'COMP-5', 'COMPUTATIONAL', 'COMPUTATIONAL-3',
    'COMPUTE', 'CONFIGURATION', 'CONTAINS', 'CONTENT', 'CONTINUE', 'CONTROL', 'CONTROLS',
    'CONVERTING', 'COPY', 'CORR', 'CORRESPONDING', 'COUNT', 'CURRENCY', 'DATA', 'DATE',
    'DAY', 'DAY-OF-WEEK', 'DE', 'DEBUG-CONTENTS', 'DEBUG-ITEM', 'DEBUG-LINE', 'DEBUG-NAME',
    'DEBUG-SUB-1', 'DEBUG-SUB-2', 'DEBUG-SUB-3', 'DEBUGGING', 'DECIMAL-POINT', 'DECLARATIVES',
    'DELETE', 'DELIMITED', 'DELIMITER', 'DEPENDING', 'DESCENDING', 'DESTINATION', 'DETAIL',
    'DISABLE', 'DISPLAY', 'DIVIDE', 'DIVISION', 'DOWN', 'DUPLICATES', 'DYNAMIC', 'EGI',
    'ELSE', 'EMI', 'ENABLE', 'END', 'END-ADD', 'END-CALL', 'END-COMPUTE', 'END-DELETE',
    'END-DIVIDE', 'END-EVALUATE', 'END-EXEC', 'END-IF', 'END-MULTIPLY', 'END-OF-PAGE',
    'END-PERFORM', 'END-READ', 'END-RECEIVE', 'END-RETURN', 'END-REWRITE', 'END-SEARCH',
    'END-START', 'END-STRING', 'END-SUBTRACT', 'END-UNSTRING', 'END-WRITE', 'ENTER',
    'ENVIRONMENT', 'EOP', 'EQUAL', 'ERROR', 'ESI', 'EVALUATE', 'EVERY', 'EXCEPTION', 'EXEC',
    'EXIT', 'EXTEND', 'EXTERNAL', 'FALSE', 'FD', 'FILE', 'FILE-CONTROL', 'FILLER', 'FINAL',
    'FIRST', 'FOOTING', 'FOR', 'FROM', 'FUNCTION', 'GENERATE', 'GIVING', 'GLOBAL', 'GO',
    'GOBACK', 'GREATER', 'GROUP', 'HEADING', 'HIGH-VALUE', 'HIGH-VALUES', 'I-O',
    'I-O-CONTROL', 'ID', 'IDENTIFICATION', 'IF', 'IN', 'INDEX', 'INDEXED', 'INDICATE',
    'INITIAL', 'INITIALIZE', 'INITIATE', 'INPUT', 'INPUT-OUTPUT', 'INSPECT', 'INSTALLATION',
    'INTO', 'INVALID', 'IS', 'JUST', 'JUSTIFIED', 'KEY', 'LABEL', 'LAST', 'LEADING', 'LEFT',
    'LENGTH', 'LESS', 'LIMIT', 'LIMITS', 'LINAGE', 'LINE', 'LINE-COUNTER', 'LINES',
    'LINKAGE', 'LOCAL-STORAGE', 'LOCK', 'LOW-VALUE', 'LOW-VALUES', 'MEMORY', 'MERGE',
    'MESSAGE', 'MODE', 'MODULES', 'MOVE', 'MULTIPLE', 'MULTIPLY', 'NATIVE', 'NEGATIVE',
    'NEXT', 'NO', 'NOT', 'NUMBER', 'NUMERIC', 'OBJECT-COMPUTER', 'OCCURS', 'OF', 'OFF',
    'OMITTED', 'ON', 'OPEN', 'OPTIONAL', 'OR', 'ORDER', 'ORGANIZATION', 'OTHER', 'OUTPUT',
    'OVERFLOW', 'PACKED-DECIMAL', 'PADDING', 'PAGE', 'PAGE-COUNTER', 'PERFORM', 'PF', 'PH',
    'PIC', 'PICTURE', 'PLUS', 'POINTER', 'POSITION', 'POSITIVE', 'PRINTING', 'PROCEDURE',
    'PROCEDURES', 'PROCEED', 'PROGRAM', 'PROGRAM-ID', 'PURGE', 'QUEUE', 'QUOTE', 'QUOTES',
    'RANDOM', 'RD', 'READ', 'RECEIVE', 'RECORD', 'RECORDS', 'REDEFINES', 'REEL', 'REFERENCE',
    'REFERENCES', 'RELATIVE', 'RELEASE', 'REMAINDER', 'REMOVAL', 'RENAMES', 'REPLACE',
    'REPLACING', 'REPORT', 'REPORTING', 'REPORTS', 'RERUN', 'RESERVE', 'RESET', 'RETURN',
    'RETURNING', 'REVERSED', 'REWIND', 'REWRITE', 'RF', 'RH', 'RIGHT', 'ROUNDED', 'RUN',
    'SAME', 'SD', 'SEARCH', 'SECTION', 'SECURITY', 'SEGMENT', 'SEGMENT-LIMIT', 'SELECT',
    'SEND', 'SENTENCE', 'SEPARATE', 'SEQUENCE', 'SEQUENTIAL', 'SET', 'SIGN', 'SIZE', 'SORT',
    'SORT-MERGE', 'SOURCE', 'SOURCE-COMPUTER', 'SPACE', 'SPACES', 'SPECIAL-NAMES', 'SQL',
    'SQLCA', 'STANDARD', 'STANDARD-1', 'STANDARD-2', 'START', 'STATUS', 'STOP', 'STRING',
    'SUB-QUEUE-1', 'SUB-QUEUE-2', 'SUB-QUEUE-3', 'SUBTRACT', 'SUM', 'SUPPRESS', 'SYMBOLIC',
    'SYNC', 'SYNCHRONIZED', 'TABLE', 'TALLYING', 'TAPE', 'TERMINAL', 'TERMINATE', 'TEST',
    'TEXT', 'THAN', 'THEN', 'THROUGH', 'THRU', 'TIME', 'TIMES', 'TO', 'TOP', 'TRAILING',
    'TRUE', 'TYPE', 'UNIT', 'UNSTRING', 'UNTIL', 'UP', 'UPON', 'USAGE', 'USE', 'USING',
    'VALUE', 'VALUES', 'VARYING', 'WHEN', 'WITH', 'WORDS', 'WORKING-STORAGE', 'WRITE',
    'ZERO', 'ZEROES', 'ZEROS', 'CICS', 'DLI',
  ]);

  // ---------- Escaping & Normalization ----------
  const escHtml = (s) => String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
  const escAttr = (s) => escHtml(s).replace(/"/g, '&quot;').replace(/'/g, '&#39;');

  function normalizePath(raw) {
    let p = String(raw || '').trim();
    if (!p) return '';
    if (p.startsWith('f:') || p.startsWith('m:')) p = p.slice(2);
    p = p.replace(/\\/g, '/');
    while (p.startsWith('./')) p = p.slice(2);
    return p;
  }

  function baseName(path) {
    const p = normalizePath(path);
    return p ? (p.split('/').pop() || p) : '';
  }

  function stemOf(path) {
    const b = baseName(path);
    const dot = b.lastIndexOf('.');
    return (dot > 0 ? b.slice(0, dot) : b).toUpperCase();
  }

  function isCobolLanguage(lang, path) {
    const l = String(lang || '').trim().toUpperCase();
    if (l === 'COBOL' || l === 'COPYBOOK') return true;
    if (l && l !== 'TEXT' && l !== 'UNKNOWN') return false;
    return /\.(?:cbl|cob|cobol|cpy|copy)$/i.test(normalizePath(path));
  }

  function formatLevel(lvl) {
    const s = String(lvl ?? '').trim();
    if (/^\d$/.test(s)) return '0' + s;
    return s;
  }

  function getGraph() {
    return (SC && SC.graph) || (typeof window !== 'undefined' && window.FLOORPLAN) || {};
  }

  function getServer() {
    return (typeof window !== 'undefined' && window.FLOORPLAN_SERVER) || null;
  }

  function getViewerState() {
    const cv = typeof window !== 'undefined' ? window.ZL_CODE_VIEWER : null;
    if (!cv) return null;
    let raw = null;
    if (typeof cv.getState === 'function') raw = cv.getState();
    else if (cv._internal && typeof cv._internal.getState === 'function') raw = cv._internal.getState();
    if (!raw || typeof raw !== 'object') return null;
    const split = raw.split && typeof raw.split === 'object' ? raw.split : null;
    return {
      open: Boolean(raw.open),
      path: normalizePath(raw.path || ''),
      name: String(raw.name || baseName(raw.path || '')),
      language: String(raw.language || ''),
      lines: Array.isArray(raw.lines) ? raw.lines : [],
      startLine: Number(raw.startLine) || 1,
      endLine: Number(raw.endLine) || 0,
      analysis: raw.analysis || null,
      splitOpen: Boolean(raw.splitOpen !== undefined ? raw.splitOpen : split?.open),
      splitPath: normalizePath(raw.splitPath !== undefined ? raw.splitPath : (split?.path || '')),
      splitLanguage: String(raw.splitLanguage !== undefined ? raw.splitLanguage : (split?.language || '')),
      splitLines: Array.isArray(raw.splitLines) ? raw.splitLines : (Array.isArray(split?.lines) ? split.lines : []),
      splitStartLine: Number(raw.splitStartLine !== undefined ? raw.splitStartLine : split?.startLine) || 1,
    };
  }

  function getViewerMeta() {
    const cv = typeof window !== 'undefined' ? window.ZL_CODE_VIEWER : null;
    if (!cv) return null;
    let raw = null;
    if (typeof cv.getMeta === 'function') raw = cv.getMeta();
    else if (typeof cv.getState === 'function') raw = cv.getState();
    else if (cv._internal && typeof cv._internal.getState === 'function') raw = cv._internal.getState();
    if (!raw || typeof raw !== 'object') return null;
    const split = raw.split && typeof raw.split === 'object' ? raw.split : null;
    return {
      open: Boolean(raw.open),
      path: normalizePath(raw.path || ''),
      name: String(raw.name || baseName(raw.path || '')),
      language: String(raw.language || ''),
      kind: String(raw.kind || ''),
      startLine: Number(raw.startLine) || 1,
      endLine: Number(raw.endLine) || 0,
      splitOpen: Boolean(raw.splitOpen !== undefined ? raw.splitOpen : split?.open),
      splitPath: normalizePath(raw.splitPath !== undefined ? raw.splitPath : (split?.path || '')),
      splitLanguage: String(raw.splitLanguage !== undefined ? raw.splitLanguage : (split?.language || '')),
      splitStartLine: Number(raw.splitStartLine !== undefined ? raw.splitStartLine : split?.startLine) || 1,
    };
  }

  function findFilePathByName(name) {
    const up = String(name || '').trim().toUpperCase();
    if (!up) return '';
    const G = getGraph();
    const files = Array.isArray(G.files) ? G.files : [];
    for (const f of files) {
      if (!f || !f.p) continue;
      if (String(f.name || '').toUpperCase() === up || stemOf(f.p) === up) {
        return normalizePath(f.p);
      }
    }
    return '';
  }

  function setViewerFlowHighlights(events) {
    const cv = typeof window !== 'undefined' ? window.ZL_CODE_VIEWER : null;
    if (cv && typeof cv.setFlowHighlights === 'function') {
      try {
        cv.setFlowHighlights(Array.isArray(events) ? events : []);
      } catch {
        /* ignore viewer highlight errors */
      }
    }
  }

  // ---------- LRU Cache Helpers ----------
  function lruGet(map, key) {
    if (!map.has(key)) return undefined;
    const val = map.get(key);
    map.delete(key);
    map.set(key, val);
    return val;
  }

  function lruSet(map, key, val, maxEntries) {
    if (map.has(key)) map.delete(key);
    map.set(key, val);
    while (map.size > maxEntries) {
      const oldest = map.keys().next().value;
      map.delete(oldest);
    }
  }

  // ---------- Module State ----------
  const state = {
    graphSha: '',
    symbolCache: new Map(),
    symbolInFlight: new Map(),
    dataflowCache: new Map(),
    // Hover Tooltip
    tipOpen: false,
    tipSymbol: null,
    tipPath: '',
    tipAnchorRect: null,
    hoverTimer: null,
    leaveTimer: null,
    pendingHoverKey: '',
    // Paragraph Call Tree Modal
    paraOpen: false,
    paraPath: '',
    paraName: '',
    paraTree: null,
    paraFilter: '',
    paraCollapsed: new Set(),
    // Field-Level Data Flow Modal
    dfOpen: false,
    dfPath: '',
    dfName: '',
    dfField: '',
    dfData: null,
    dfLoading: false,
    dfError: '',
    dfRoleFilter: 'all',
    dfHighlightsOn: true,
    dfTrail: [],
    dfFetchSeq: 0,
    // Cross-Program Field Impact Modal
    fiOpen: false,
    fiField: '',
    fiNewPic: '',
    fiCopybook: '',
    fiData: null,
    fiLoading: false,
    fiError: '',
    fiFetchSeq: 0,
    // Focus restoration
    prevFocus: null,
  };

  function hasCodeViewer() {
    if (typeof window !== 'undefined' && window.FLOORPLAN_FEATURES && typeof window.FLOORPLAN_FEATURES.codeViewer === 'boolean') {
      return window.FLOORPLAN_FEATURES.codeViewer;
    }
    if (typeof window !== 'undefined' && typeof window.ZL_HAS_CODE_VIEWER === 'function') {
      return Boolean(window.ZL_HAS_CODE_VIEWER());
    }
    return true;
  }

  function isFieldImpactAvailable() {
    if (!hasCodeViewer()) return false;
    const srv = getServer();
    if (!srv) return false;
    if (typeof window !== 'undefined' && window.Floorplan?.exported) return false;
    return true;
  }

  const handledEvents = new WeakSet();
  const boundDrawers = new WeakSet();

  function ensureCacheFresh() {
    const sha = String(getServer()?.graphSha || '');
    if (sha && state.graphSha && sha !== state.graphSha) {
      clearCache();
    }
    if (sha) state.graphSha = sha;
  }

  function clearCache() {
    state.symbolCache.clear();
    state.symbolInFlight.clear();
    state.dataflowCache.clear();
  }

  // ---------- Network Fetch Helper ----------
  async function fetchJson(url) {
    const server = getServer();
    if (!server) return null;
    if (typeof window !== 'undefined' && typeof window.ZL_UTIL?.apiFetch === 'function') {
      return window.ZL_UTIL.apiFetch(url);
    }
    if (typeof fetch !== 'function') return null;
    const headers = {};
    if (server.token !== undefined && server.token !== null && server.token !== '') {
      headers['X-Floorplan-Token'] = String(server.token);
    }
    const res = await fetch(url, { headers, cache: 'no-store' });
    if (!res.ok) return null;
    return res.json();
  }

  // ---------- Client-Side COBOL Symbol Extraction (Offline Fallback) ----------
  function cleanCobolLine(rawLine) {
    let s = String(rawLine ?? '');
    if (!s) return '';
    // Fixed-format comment in col 7 (* or /)
    if (s.length >= 7 && /^[0-9A-Za-z ]{6}[*/]/.test(s)) return '';
    // Free-format comment
    if (/^\s*\*>/.test(s)) return '';
    // Strip fixed-format sequence area if clearly numeric cols 1-6 + space in col 7
    if (s.length >= 7 && /^[0-9]{6}[ \t]/.test(s)) {
      s = '       ' + s.slice(7);
      if (s.length > 72) s = s.slice(0, 72);
    }
    // Strip inline *> comment outside quotes
    let inQuote = null;
    for (let i = 0; i < s.length - 1; i += 1) {
      const ch = s[i];
      if (inQuote) {
        if (ch === inQuote) inQuote = null;
      } else if (ch === "'" || ch === '"') {
        inQuote = ch;
      } else if (ch === '*' && s[i + 1] === '>') {
        s = s.slice(0, i);
        break;
      }
    }
    return s;
  }

  function extractClientSymbols(lines, path = '', startLine = 1) {
    const normPath = normalizePath(path);
    const symbols = {};
    const list = Array.isArray(lines) ? lines : [];
    const baseLine = Number(startLine) || 1;
    let section = '';
    const stack = []; // { levelNum, name, pic }
    let lastNon88 = null;

    let stmtBuf = '';
    let stmtLine = 0;

    const flushStmt = () => {
      const raw = stmtBuf.trim();
      stmtBuf = '';
      if (!raw) return;
      const lineNo = stmtLine;
      const up = raw.toUpperCase();

      if (/\bPROCEDURE\s+DIVISION\b/.test(up)) return;

      const secMatch = /^\s*(FILE|WORKING-STORAGE|LOCAL-STORAGE|LINKAGE|COMMUNICATION|REPORT|SCREEN)\s+SECTION\b/i.exec(raw);
      if (secMatch) {
        section = secMatch[1].toUpperCase();
        stack.length = 0;
        lastNon88 = null;
        return;
      }

      const declMatch = /^\s*(0?[1-9]|[1-4][0-9]|66|77|88)\s+([A-Za-z][A-Za-z0-9-]*)(.*)$/i.exec(raw);
      if (!declMatch) return;

      const levelNum = parseInt(declMatch[1], 10);
      const levelStr = formatLevel(levelNum);
      const name = declMatch[2].toUpperCase();
      const rest = declMatch[3].replace(/\.\s*$/, '');

      if (name === 'FILLER') {
        if (levelNum !== 88) {
          while (stack.length && stack[stack.length - 1].levelNum >= levelNum) stack.pop();
          stack.push({ levelNum, name: 'FILLER', pic: '' });
          lastNon88 = null;
        }
        return;
      }

      const picMatch = /\bPIC(?:TURE)?(?:\s+IS)?\s+([^\s.,;]+)/i.exec(rest);
      const pic = picMatch ? picMatch[1].toUpperCase() : '';

      const usageMatch = /\b(?:USAGE(?:\s+IS)?\s+)?(COMP(?:UTATIONAL)?(?:-[1-5X])?|BINARY|PACKED-DECIMAL|DISPLAY|POINTER|INDEX|FUNCTION-POINTER|PROCEDURE-POINTER)\b/i.exec(rest);
      const usage = usageMatch ? usageMatch[1].toUpperCase() : '';

      const redefMatch = /\bREDEFINES\s+([A-Za-z][A-Za-z0-9-]*)/i.exec(rest);
      const redefines = redefMatch ? redefMatch[1].toUpperCase() : '';

      const occursMatch = /\bOCCURS\s+(\d+(?:\s+TO\s+\d+)?(?:\s+TIMES)?(?:\s+DEPENDING\s+ON\s+[A-Za-z][A-Za-z0-9-]*)?)/i.exec(rest);
      const occurs = occursMatch ? occursMatch[1].replace(/\s+/g, ' ').trim().toUpperCase() : '';

      const valMatch = /\bVALUES?(?:\s+(?:IS|ARE))?\s+(.+?)(?=\s+(?:REDEFINES|OCCURS|PIC|PICTURE|USAGE|COMP|BINARY|PACKED-DECIMAL|SYNC|JUST|BLANK|GLOBAL|EXTERNAL)\b|$)/i.exec(rest);
      const value = valMatch ? valMatch[1].trim() : '';

      if (levelNum === 88) {
        const parentItem = lastNon88;
        const condObj = { name, value, line: lineNo };
        if (parentItem && symbols[parentItem.name]) {
          symbols[parentItem.name].conditions.push(condObj);
        }
        symbols[name] = {
          name,
          level: '88',
          pic: '',
          usage: '',
          value,
          redefines: '',
          occurs: '',
          parent: parentItem ? parentItem.name : '',
          parentPic: parentItem ? parentItem.pic : '',
          section: section || 'WORKING-STORAGE',
          path: normPath,
          line: lineNo,
          fromCopybook: false,
          conditions: [],
        };
        return;
      }

      if (levelNum === 77 || levelNum === 1) {
        stack.length = 0;
      } else {
        while (stack.length && stack[stack.length - 1].levelNum >= levelNum) {
          stack.pop();
        }
      }

      const parentEntry = stack.length ? stack[stack.length - 1] : null;
      const sym = {
        name,
        level: levelStr,
        pic,
        usage,
        value,
        redefines,
        occurs,
        parent: parentEntry && parentEntry.name !== 'FILLER' ? parentEntry.name : '',
        parentPic: '',
        section: section || 'WORKING-STORAGE',
        path: normPath,
        line: lineNo,
        fromCopybook: false,
        conditions: [],
      };
      symbols[name] = sym;
      if (levelNum !== 77 && levelNum !== 66) {
        stack.push({ levelNum, name, pic });
      }
      lastNon88 = sym;
    };

    for (let i = 0; i < list.length; i += 1) {
      const cleaned = cleanCobolLine(list[i]);
      const trimmed = cleaned.trim();
      if (!trimmed) continue;
      if (/\bPROCEDURE\s+DIVISION\b/i.test(trimmed)) {
        flushStmt();
        break;
      }
      // If starting a new section or new level declaration while previous was unterminated, flush first
      if (stmtBuf && (/^(?:0?[1-9]|[1-4][0-9]|66|77|88)\s+[A-Za-z]/i.test(trimmed)
        || /^(?:FILE|WORKING-STORAGE|LOCAL-STORAGE|LINKAGE|COMMUNICATION|REPORT|SCREEN)\s+SECTION\b/i.test(trimmed))) {
        flushStmt();
      }
      if (!stmtBuf) stmtLine = baseLine + i;
      stmtBuf = stmtBuf ? `${stmtBuf} ${trimmed}` : trimmed;
      if (trimmed.endsWith('.')) {
        flushStmt();
      }
    }
    flushStmt();

    return {
      path: normPath,
      language: 'COBOL',
      symbols,
      copybooksLoaded: 0,
      count: Object.keys(symbols).length,
      source: 'client',
    };
  }

  function normalizeSymbolMap(rawSymbols) {
    const out = {};
    if (!rawSymbols || typeof rawSymbols !== 'object') return out;
    for (const [k, v] of Object.entries(rawSymbols)) {
      if (!v || typeof v !== 'object') continue;
      const up = String(v.name || k || '').trim().toUpperCase();
      if (!up) continue;
      out[up] = {
        name: up,
        level: formatLevel(v.level),
        pic: String(v.pic || ''),
        usage: String(v.usage || ''),
        value: v.value !== undefined && v.value !== null ? String(v.value) : '',
        redefines: String(v.redefines || '').toUpperCase(),
        occurs: v.occurs !== undefined && v.occurs !== null ? String(v.occurs) : '',
        parent: String(v.parent || '').toUpperCase(),
        parentPic: String(v.parentPic || ''),
        section: String(v.section || ''),
        path: normalizePath(v.path || ''),
        line: Number(v.line) || 0,
        fromCopybook: Boolean(v.fromCopybook),
        conditions: Array.isArray(v.conditions)
          ? v.conditions.map((c) => ({
            name: String(c?.name || '').toUpperCase(),
            value: c?.value !== undefined && c?.value !== null ? String(c.value) : '',
            line: Number(c?.line) || 0,
          })).filter((c) => c.name)
          : [],
      };
    }
    return out;
  }

  async function loadSymbolsForPath(path, lines = null, startLine = 1) {
    ensureCacheFresh();
    const normPath = normalizePath(path);
    if (!normPath) return null;

    const cached = lruGet(state.symbolCache, normPath);
    if (cached && (cached.source === 'live' || !getServer()?.sourceSymbols)) {
      return cached;
    }

    const server = getServer();
    if (server && server.sourceSymbols === true) {
      if (state.symbolInFlight.has(normPath)) {
        return state.symbolInFlight.get(normPath);
      }
      const url = `/api/source/symbols?path=${encodeURIComponent(normPath)}`;
      const p = (async () => {
        try {
          const payload = await fetchJson(url);
          if (payload && payload.symbols && typeof payload.symbols === 'object') {
            const normalized = {
              path: normalizePath(payload.path || normPath),
              language: String(payload.language || 'COBOL'),
              symbols: normalizeSymbolMap(payload.symbols),
              copybooksLoaded: Array.isArray(payload.copybooksLoaded)
                ? payload.copybooksLoaded.length
                : (Number(payload.copybooksLoaded) || 0),
              count: Number(payload.count) || Object.keys(payload.symbols).length,
              source: 'live',
            };
            lruSet(state.symbolCache, normPath, normalized, MAX_SYMBOL_CACHE);
            return normalized;
          }
        } catch {
          /* fall through to client-side extraction */
        } finally {
          state.symbolInFlight.delete(normPath);
        }
        if (Array.isArray(lines) && lines.length) {
          const fallback = extractClientSymbols(lines, normPath, startLine);
          lruSet(state.symbolCache, normPath, fallback, MAX_SYMBOL_CACHE);
          return fallback;
        }
        return cached || null;
      })();
      state.symbolInFlight.set(normPath, p);
      return p;
    }

    if (Array.isArray(lines) && lines.length) {
      const extracted = extractClientSymbols(lines, normPath, startLine);
      lruSet(state.symbolCache, normPath, extracted, MAX_SYMBOL_CACHE);
      return extracted;
    }
    return cached || null;
  }

  function getCachedSymbolsSync(path, lines = null, startLine = 1) {
    ensureCacheFresh();
    const normPath = normalizePath(path);
    if (!normPath) return null;
    const cached = lruGet(state.symbolCache, normPath);
    if (cached) return cached;
    if (Array.isArray(lines) && lines.length) {
      const extracted = extractClientSymbols(lines, normPath, startLine);
      lruSet(state.symbolCache, normPath, extracted, MAX_SYMBOL_CACHE);
      return extracted;
    }
    return null;
  }

  function lookupSymbol(name, pathOrOpts = null) {
    const up = String(name || '').trim().toUpperCase();
    if (!up) return null;
    const vs = getViewerState();
    let path = '';
    let lines = null;
    let startLine = 1;
    if (typeof pathOrOpts === 'string') {
      path = normalizePath(pathOrOpts);
      if (vs && vs.path === path) {
        lines = vs.lines;
        startLine = vs.startLine;
      } else if (vs && vs.splitPath === path) {
        lines = vs.splitLines;
        startLine = vs.splitStartLine;
      }
    } else if (pathOrOpts && typeof pathOrOpts === 'object') {
      path = normalizePath(pathOrOpts.path || vs?.path || '');
      lines = Array.isArray(pathOrOpts.lines) ? pathOrOpts.lines : (vs?.lines || null);
      startLine = Number(pathOrOpts.startLine) || vs?.startLine || 1;
    } else if (vs) {
      path = vs.path;
      lines = vs.lines;
      startLine = vs.startLine;
    }
    const entry = getCachedSymbolsSync(path, lines, startLine);
    if (entry && entry.symbols && entry.symbols[up]) return entry.symbols[up];
    // If inspecting a split copybook, also check primary program symbols
    if (vs && vs.path && vs.path !== path) {
      const primary = getCachedSymbolsSync(vs.path, vs.lines, vs.startLine);
      if (primary && primary.symbols && primary.symbols[up]) return primary.symbols[up];
    }
    return null;
  }

  // ---------- Feature 1: Data-Item Hover Tooltip ----------
  function extractTokenAtOffset(text, offset) {
    const s = String(text ?? '');
    if (!s) return '';
    let pos = Math.max(0, Math.min(Number(offset) || 0, s.length));
    const isWord = (ch) => /[A-Za-z0-9_-]/.test(ch);
    if (pos >= s.length || !isWord(s[pos])) {
      if (pos > 0 && isWord(s[pos - 1])) pos -= 1;
      else return '';
    }
    let start = pos;
    let end = pos;
    while (start > 0 && isWord(s[start - 1])) start -= 1;
    while (end < s.length && isWord(s[end])) end += 1;
    const tok = s.slice(start, end).replace(/^-+|-+$/g, '');
    if (!/^[A-Za-z][A-Za-z0-9-]*$/.test(tok)) return '';
    return tok.toUpperCase();
  }

  function extractTokenFromEvent(e, symbolMap) {
    const target = e && e.target;
    if (!target) return '';

    // 1. Explicit data-symbol or custom test override
    const explicit = target.dataset?.symbol || target.getAttribute?.('data-symbol') || e.detail?.symbol || '';
    if (explicit) return String(explicit).trim().toUpperCase();

    // 2. Native caret hit-testing on text nodes
    const x = typeof e.clientX === 'number' ? e.clientX : null;
    const y = typeof e.clientY === 'number' ? e.clientY : null;
    if (x !== null && y !== null && typeof document !== 'undefined') {
      try {
        if (typeof document.caretPositionFromPoint === 'function') {
          const cp = document.caretPositionFromPoint(x, y);
          if (cp && cp.offsetNode && cp.offsetNode.nodeType === 3) {
            const w = extractTokenAtOffset(cp.offsetNode.nodeValue, cp.offset);
            if (w) return w;
          }
        } else if (typeof document.caretRangeFromPoint === 'function') {
          const range = document.caretRangeFromPoint(x, y);
          if (range && range.startContainer && range.startContainer.nodeType === 3) {
            const w = extractTokenAtOffset(range.startContainer.nodeValue, range.startOffset);
            if (w) return w;
          }
        }
      } catch {
        /* ignore caret errors in synthetic or detached DOM */
      }
    }

    // 3. Fallback: inspect hovered span textContent (e.g. .zl-tok-* or single-word element)
    const txt = String(target.textContent || '').trim();
    if (!txt) return '';
    const single = txt.replace(/^[:('"]+|[:,.)'"]+$/g, '');
    if (/^[A-Za-z][A-Za-z0-9-]*$/.test(single)) {
      return single.toUpperCase();
    }
    if (symbolMap && typeof symbolMap === 'object') {
      const words = txt.match(/[A-Za-z][A-Za-z0-9-]*/g) || [];
      for (const w of words) {
        const up = w.toUpperCase();
        if (symbolMap[up]) return up;
      }
    }
    return '';
  }

  function renderTooltipHtml(sym, activePath = '', symbolMap = null) {
    if (!sym) return '';
    const lvl = formatLevel(sym.level);
    const is88 = lvl === '88';
    const parentSym = sym.parent && symbolMap ? symbolMap[sym.parent] : null;
    const parentLvl = parentSym && parentSym.level ? `${formatLevel(parentSym.level)} ` : '';
    const originPath = sym.path || activePath;
    const originText = originPath
      ? `${originPath}${sym.line ? ` · L${sym.line}` : ''}`
      : (sym.line ? `L${sym.line}` : '');
    const isExternalCopy = Boolean(sym.fromCopybook || (sym.path && activePath && normalizePath(sym.path) !== normalizePath(activePath)));

    let bodyHtml = '';
    if (is88) {
      const parentClause = sym.parent
        ? ` (on <strong>${escHtml(sym.parent)}</strong>${sym.parentPic ? ` PIC ${escHtml(sym.parentPic)}` : ''})`
        : '';
      bodyHtml += `<div class="zl-itip-88-ctx">88 <strong>${escHtml(sym.name)}</strong> · VALUE <span class="zl-itip-88-val">${escHtml(sym.value || '—')}</span>${parentClause}</div>`;
    }

    const metaParts = [];
    if (!is88 && sym.parent) {
      metaParts.push(`<span class="zl-itip-meta-chip">in ${escHtml(parentLvl)}${escHtml(sym.parent)}</span>`);
    }
    if (sym.redefines) {
      metaParts.push(`<span class="zl-itip-meta-chip is-redef">REDEFINES ${escHtml(sym.redefines)}</span>`);
    }
    if (sym.occurs) {
      metaParts.push(`<span class="zl-itip-meta-chip is-occurs">OCCURS ${escHtml(sym.occurs)}</span>`);
    }
    if (!is88 && sym.value) {
      metaParts.push(`<span class="zl-itip-meta-chip is-val">VALUE ${escHtml(sym.value)}</span>`);
    }
    if (metaParts.length) {
      bodyHtml += `<div class="zl-itip-meta">${metaParts.join('')}</div>`;
    }

    if (originText) {
      const cpyBadge = sym.fromCopybook ? '<span class="zl-itip-cpy-tag">COPYBOOK</span>' : '';
      bodyHtml += `<div class="zl-itip-origin">${cpyBadge}${escHtml(originText)}</div>`;
    }

    if (Array.isArray(sym.conditions) && sym.conditions.length) {
      const pills = sym.conditions.slice(0, 16).map((c) => (
        `<span class="zl-itip-cond-pill" title="${escAttr(c.line ? `L${c.line}` : '')}">88 ${escHtml(c.name)} <span class="zl-itip-cond-eq">=</span> ${escHtml(c.value || '—')}</span>`
      )).join('');
      const more = sym.conditions.length > 16
        ? `<span class="zl-itip-cond-pill">+${sym.conditions.length - 16} more</span>`
        : '';
      bodyHtml += `<div class="zl-itip-conds-wrap"><div class="zl-itip-conds-lbl">88-Level Conditions (${sym.conditions.length})</div><div class="zl-itip-conds">${pills}${more}</div></div>`;
    }

    const gotoTitle = isExternalCopy ? 'Jump to definition in copybook' : 'Jump to definition line';
    const impactBtn = isFieldImpactAvailable()
      ? `<button type="button" class="zl-itip-btn" data-act="tip-impact" data-field="${escAttr(sym.name)}" data-copybook="${escAttr(sym.fromCopybook ? (sym.path || '') : '')}" title="Check field change impact across programs">Field Impact</button>`
      : '';
    return (
      `<div class="zl-itip-hdr">`
      + (lvl ? `<span class="zl-itip-lvl${is88 ? ' is-88' : ''}">${escHtml(lvl)}</span>` : '')
      + `<span class="zl-itip-name">${escHtml(sym.name)}</span>`
      + (sym.pic ? `<span class="zl-itip-pic">PIC ${escHtml(sym.pic)}</span>` : '')
      + (sym.usage ? `<span class="zl-itip-usage">${escHtml(sym.usage)}</span>` : '')
      + (sym.section ? `<span class="zl-itip-sec">${escHtml(sym.section)}</span>` : '')
      + `</div>`
      + `<div class="zl-itip-body">${bodyHtml}</div>`
      + `<div class="zl-itip-foot">`
      + `<button type="button" class="zl-itip-btn is-primary" data-act="tip-trace" data-field="${escAttr(sym.name)}">Trace Flow</button>`
      + impactBtn
      + `<button type="button" class="zl-itip-btn" data-act="tip-goto" data-path="${escAttr(originPath)}" data-line="${escAttr(String(sym.line || 1))}" data-copybook="${isExternalCopy ? '1' : '0'}" title="${escAttr(gotoTitle)}">Go to Def</button>`
      + `</div>`
    );
  }

  function clearHoverTimers() {
    if (state.hoverTimer) {
      clearTimeout(state.hoverTimer);
      state.hoverTimer = null;
    }
    if (state.leaveTimer) {
      clearTimeout(state.leaveTimer);
      state.leaveTimer = null;
    }
  }

  function positionTooltip(anchorRect) {
    if (!elTip || !anchorRect) return;
    const vw = typeof window !== 'undefined' && window.innerWidth ? window.innerWidth : 1280;
    const vh = typeof window !== 'undefined' && window.innerHeight ? window.innerHeight : 800;
    const tipW = Math.min(410, vw - 24);
    const tipH = (elTip.offsetHeight && elTip.offsetHeight > 40) ? elTip.offsetHeight : 200;
    let left = (anchorRect.left ?? 16);
    if (left + tipW > vw - 12) left = Math.max(12, vw - tipW - 12);
    if (left < 12) left = 12;
    let top = (anchorRect.bottom ?? (anchorRect.top ?? 16) + 20) + 8;
    if (top + tipH > vh - 12) {
      const above = (anchorRect.top ?? top) - tipH - 8;
      top = above >= 12 ? above : Math.max(12, vh - tipH - 12);
    }
    if (elTip.style) {
      elTip.style.left = `${Math.round(left)}px`;
      elTip.style.top = `${Math.round(top)}px`;
    }
  }

  const animTimers = { tip: null, para: null, df: null, fi: null };
  const animRafs = { tip: 0, para: 0, df: 0, fi: 0 };

  function syncIntelScrollLock() {
    if (typeof document !== 'undefined') {
      document.body?.classList?.toggle?.('zl-intel-scroll-lock', Boolean(state.paraOpen || state.dfOpen || state.fiOpen));
    }
  }

  function cancelIntelAnim(key) {
    if (animTimers[key] !== null) {
      clearTimeout(animTimers[key]);
      animTimers[key] = null;
    }
    if (animRafs[key]) {
      if (typeof cancelAnimationFrame === 'function') cancelAnimationFrame(animRafs[key]);
      animRafs[key] = 0;
    }
  }

  function animateShowEl(el, key, isOpenFn = null) {
    if (!el) return;
    cancelIntelAnim(key);
    el.classList?.remove?.('is-closing');
    el.hidden = false;
    const reduced = typeof window !== 'undefined' && Boolean(window.ZL_UTIL?.prefersReducedMotion?.());
    if (typeof requestAnimationFrame === 'function' && !reduced) {
      animRafs[key] = requestAnimationFrame(() => {
        animRafs[key] = 0;
        if (!el.hidden && (!isOpenFn || isOpenFn())) el.classList?.add?.('is-open');
      });
    } else {
      el.classList?.add?.('is-open');
    }
  }

  function animateHideEl(el, key, isOpenFn, durationMs = 190) {
    if (!el) return;
    cancelIntelAnim(key);
    el.classList?.remove?.('is-open');
    const reduced = typeof window !== 'undefined' && Boolean(window.ZL_UTIL?.prefersReducedMotion?.());
    if (typeof requestAnimationFrame === 'function' && !reduced && !el.hidden) {
      el.classList?.add?.('is-closing');
      animTimers[key] = setTimeout(() => {
        animTimers[key] = null;
        if (!isOpenFn()) {
          el.hidden = true;
          el.classList?.remove?.('is-closing');
        }
      }, durationMs);
    } else {
      el.hidden = true;
      el.classList?.remove?.('is-closing');
    }
  }

  function showTooltipForSymbol(sym, activePath, anchorRect, symbolMap = null) {
    if (!ensureDom() || !elTip || !sym) return;
    clearHoverTimers();
    state.tipOpen = true;
    state.tipSymbol = sym;
    state.tipPath = normalizePath(activePath || sym.path || '');
    state.tipAnchorRect = anchorRect || { left: 24, top: 80, bottom: 100 };
    elTip.innerHTML = renderTooltipHtml(sym, state.tipPath, symbolMap);
    animateShowEl(elTip, 'tip', () => state.tipOpen);
    positionTooltip(state.tipAnchorRect);
  }

  function hideTooltip() {
    clearHoverTimers();
    state.pendingHoverKey = '';
    if (!state.tipOpen && (!elTip || elTip.hidden)) return;
    state.tipOpen = false;
    state.tipSymbol = null;
    if (elTip) animateHideEl(elTip, 'tip', () => state.tipOpen, 150);
  }

  function scheduleLeaveHide() {
    if (state.leaveTimer) clearTimeout(state.leaveTimer);
    state.leaveTimer = setTimeout(() => {
      state.leaveTimer = null;
      hideTooltip();
    }, HOVER_LEAVE_GRACE_MS);
  }

  function getCachedSymbolsForPane(path, isSplit, startLine) {
    ensureCacheFresh();
    const normPath = normalizePath(path);
    if (!normPath) return null;
    const cached = lruGet(state.symbolCache, normPath);
    if (cached) return cached;
    const vs = getViewerState();
    if (!vs) return null;
    const lines = isSplit && vs.splitPath === normPath
      ? vs.splitLines
      : (vs.path === normPath ? vs.lines : null);
    if (Array.isArray(lines) && lines.length) {
      const extracted = extractClientSymbols(lines, normPath, startLine);
      lruSet(state.symbolCache, normPath, extracted, MAX_SYMBOL_CACHE);
      return extracted;
    }
    return null;
  }

  function resolvePaneContext(target) {
    const vm = getViewerMeta();
    if (!vm || !vm.open) return null;
    const inSplit = Boolean(target && typeof target.closest === 'function' && target.closest('.zl-cv-split-viewport'));
    if (inSplit) {
      if (!isCobolLanguage(vm.splitLanguage, vm.splitPath)) return null;
      return {
        path: vm.splitPath,
        language: vm.splitLanguage || 'COBOL',
        startLine: vm.splitStartLine,
        isSplit: true,
        primaryPath: vm.path,
        primaryStartLine: vm.startLine,
      };
    }
    if (!isCobolLanguage(vm.language, vm.path)) return null;
    return {
      path: vm.path,
      language: vm.language || 'COBOL',
      startLine: vm.startLine,
      isSplit: false,
      primaryPath: vm.path,
      primaryStartLine: vm.startLine,
    };
  }

  function handleCodePointerHover(e, immediate = false) {
    if (!e || !e.target || typeof e.target.closest !== 'function') return;
    const codeEl = e.target.closest('.zl-cv-code');
    if (!codeEl) {
      if (state.hoverTimer) {
        clearTimeout(state.hoverTimer);
        state.hoverTimer = null;
        state.pendingHoverKey = '';
      }
      if (state.tipOpen && !e.target.closest('#zl-intel-tip')) {
        scheduleLeaveHide();
      }
      return;
    }

    const pane = resolvePaneContext(codeEl);
    if (!pane || !pane.path) return;

    const cachedEntry = getCachedSymbolsForPane(pane.path, pane.isSplit, pane.startLine);
    const primaryEntry = pane.isSplit && pane.primaryPath && pane.primaryPath !== pane.path
      ? getCachedSymbolsForPane(pane.primaryPath, false, pane.primaryStartLine)
      : null;

    let symbolMap;
    if (!pane.isSplit || !primaryEntry?.symbols) {
      symbolMap = cachedEntry?.symbols || null;
    } else if (!cachedEntry?.symbols) {
      symbolMap = primaryEntry.symbols;
    } else {
      symbolMap = { ...primaryEntry.symbols, ...cachedEntry.symbols };
    }

    // Trigger background live load if live server enabled and only client symbols loaded so far
    if (getServer()?.sourceSymbols === true && (!cachedEntry || cachedEntry.source !== 'live')) {
      loadSymbolsForPath(pane.path);
    }

    const word = extractTokenFromEvent(e, symbolMap);
    if (!word || COBOL_KEYWORDS.has(word)) {
      if (state.hoverTimer) {
        clearTimeout(state.hoverTimer);
        state.hoverTimer = null;
        state.pendingHoverKey = '';
      }
      if (state.tipOpen) scheduleLeaveHide();
      return;
    }

    const sym = symbolMap ? symbolMap[word] : null;
    if (!sym) {
      if (state.hoverTimer) {
        clearTimeout(state.hoverTimer);
        state.hoverTimer = null;
        state.pendingHoverKey = '';
      }
      if (state.tipOpen) scheduleLeaveHide();
      return;
    }

    if (state.leaveTimer) {
      clearTimeout(state.leaveTimer);
      state.leaveTimer = null;
    }

    const hoverKey = `${pane.path}::${sym.name}`;
    const rect = typeof e.clientX === 'number' && typeof e.clientY === 'number'
      ? { left: e.clientX + 6, top: e.clientY - 6, bottom: e.clientY + 12 }
      : (typeof e.target.getBoundingClientRect === 'function'
        ? e.target.getBoundingClientRect()
        : { left: 40, top: 80, bottom: 100 });

    if (immediate) {
      showTooltipForSymbol(sym, pane.path, rect, symbolMap);
      return;
    }

    if (state.tipOpen && state.tipSymbol && state.tipSymbol.name === sym.name && state.tipPath === pane.path) {
      return;
    }
    if (state.pendingHoverKey === hoverKey && state.hoverTimer) {
      return;
    }

    if (state.hoverTimer) clearTimeout(state.hoverTimer);
    state.pendingHoverKey = hoverKey;
    state.hoverTimer = setTimeout(() => {
      state.hoverTimer = null;
      state.pendingHoverKey = '';
      // Re-resolve in case live symbols finished loading during the 180ms dwell
      const freshEntry = getCachedSymbolsForPane(pane.path, pane.isSplit, pane.startLine);
      const freshSym = freshEntry?.symbols?.[word] || sym;
      const freshMap = (!pane.isSplit || !primaryEntry?.symbols)
        ? (freshEntry?.symbols || symbolMap)
        : { ...primaryEntry.symbols, ...(freshEntry?.symbols || {}) };
      showTooltipForSymbol(freshSym, pane.path, rect, freshMap);
    }, HOVER_DWELL_MS);
  }

  function bindCodeDrawerListeners() {
    if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
    const drawer = document.getElementById('zl-code-drawer');
    if (!drawer || boundDrawers.has(drawer)) return;
    boundDrawers.add(drawer);

    drawer.addEventListener('mousemove', (e) => {
      handleCodePointerHover(e, false);
    });
    drawer.addEventListener('mouseover', (e) => {
      handleCodePointerHover(e, false);
    });
    drawer.addEventListener('mouseout', (e) => {
      const rel = e && e.relatedTarget;
      if (rel && elTip && (rel === elTip || (elTip.contains && elTip.contains(rel)))) {
        return;
      }
      if (rel && typeof rel.closest === 'function' && rel.closest('.zl-cv-code')) {
        return;
      }
      if (state.hoverTimer) {
        clearTimeout(state.hoverTimer);
        state.hoverTimer = null;
        state.pendingHoverKey = '';
      }
      if (state.tipOpen) scheduleLeaveHide();
    });
    drawer.addEventListener('scroll', () => {
      hideTooltip();
    }, true);
    drawer.addEventListener('click', (e) => {
      if (!e || !e.altKey) return;
      const codeEl = e.target && typeof e.target.closest === 'function' ? e.target.closest('.zl-cv-code') : null;
      if (!codeEl) return;
      const pane = resolvePaneContext(codeEl);
      if (!pane) return;
      const entry = getCachedSymbolsForPane(pane.path, pane.isSplit, pane.startLine);
      const primaryEntry = pane.isSplit && pane.primaryPath && pane.primaryPath !== pane.path
        ? getCachedSymbolsForPane(pane.primaryPath, false, pane.primaryStartLine)
        : null;
      const syms = (!pane.isSplit || !primaryEntry?.symbols)
        ? (entry?.symbols || {})
        : { ...primaryEntry.symbols, ...(entry?.symbols || {}) };
      const word = extractTokenFromEvent(e, syms);
      if (word && syms[word]) {
        e.preventDefault?.();
        e.stopPropagation?.();
        if (e.shiftKey) {
          hideTooltip();
          openDataFlow(word, { path: pane.path, triggerEl: e.target });
        } else {
          handleCodePointerHover(e, true);
        }
      }
    });
  }

  // ---------- Feature 2: Intra-Program Paragraph Call Tree ----------
  function buildParagraphCallTree(paragraphs) {
    const rawList = Array.isArray(paragraphs) ? paragraphs : [];
    const byName = new Map();
    const ordered = [];
    let edgeCount = 0;
    let maxComplexity = 0;

    for (let i = 0; i < rawList.length; i += 1) {
      const p = rawList[i];
      if (!p || !p.name) continue;
      const up = String(p.name).trim().toUpperCase();
      if (!up || byName.has(up)) continue;
      const cx = Number(p.complexity) || 0;
      if (cx > maxComplexity) maxComplexity = cx;
      const performs = Array.isArray(p.performs)
        ? p.performs.map((e) => ({
          target: String(e?.target || '').trim().toUpperCase(),
          thru: e?.thru ? String(e.thru).trim().toUpperCase() : null,
          line: Number(e?.line) || 0,
          kind: String(e?.kind || 'perform').toLowerCase() === 'goto' ? 'goto' : 'perform',
        })).filter((e) => e.target)
        : [];
      edgeCount += performs.length;
      const item = {
        name: up,
        line: Number(p.line) || 0,
        complexity: cx,
        performedBy: Array.isArray(p.performedBy)
          ? p.performedBy
            .map((x) => String(typeof x === 'object' && x !== null ? (x.name || '') : (x || '')).trim().toUpperCase())
            .filter(Boolean)
          : [],
        performs,
        fallthrough: p.fallthrough ? String(p.fallthrough).trim().toUpperCase() : null,
        _idx: i,
      };
      byName.set(up, item);
      ordered.push(item);
    }

    // Track incoming targets from OTHER paragraphs
    const incoming = new Set();
    for (const p of ordered) {
      for (const e of p.performs) {
        if (e.target !== p.name) incoming.add(e.target);
      }
      for (const caller of p.performedBy) {
        if (caller !== p.name) incoming.add(p.name);
      }
    }

    // Roots: uncalled paragraphs in source order, else first paragraph if all cyclic
    let rootItems = ordered.filter((p) => !incoming.has(p.name));
    if (!rootItems.length && ordered.length) {
      rootItems = [ordered[0]];
    }

    let nodeSeq = 0;
    let truncated = false;

    function expand(name, edgeMeta, ancestors, depth) {
      if (nodeSeq >= MAX_TREE_NODES) {
        truncated = true;
        return null;
      }
      const id = `pt-${++nodeSeq}`;
      const para = byName.get(name) || null;
      const isRecursive = ancestors.has(name);
      const node = {
        id,
        name,
        line: para ? para.line : (edgeMeta?.line || 0),
        callLine: edgeMeta ? edgeMeta.line : 0,
        complexity: para ? para.complexity : 0,
        thru: edgeMeta?.thru || null,
        kind: edgeMeta?.kind || 'root',
        recursive: isRecursive,
        fallthrough: (!isRecursive && para) ? para.fallthrough : null,
        depth,
        children: [],
      };

      if (isRecursive || !para || depth >= MAX_TREE_DEPTH) {
        return node;
      }

      const nextAnc = new Set(ancestors);
      nextAnc.add(name);

      for (const edge of para.performs) {
        const child = expand(edge.target, edge, nextAnc, depth + 1);
        if (child) node.children.push(child);
      }
      return node;
    }

    const roots = [];
    for (const r of rootItems) {
      const built = expand(r.name, null, new Set(), 0);
      if (built) roots.push(built);
    }

    return {
      roots,
      paraCount: ordered.length,
      edgeCount,
      maxComplexity,
      truncated,
    };
  }

  function filterParaNodes(nodes, query) {
    const q = String(query || '').trim().toUpperCase();
    if (!q) return nodes;
    const out = [];
    for (const n of nodes) {
      const filteredKids = filterParaNodes(n.children || [], q);
      const selfMatch = n.name.includes(q) || (n.thru && n.thru.includes(q));
      if (selfMatch || filteredKids.length) {
        out.push({ ...n, children: filteredKids, _matched: selfMatch });
      }
    }
    return out;
  }

  function renderParaTreeListHtml(nodes, forceExpand) {
    if (!nodes || !nodes.length) return '';
    return nodes.map((n) => {
      const hasKids = Boolean(n.children && n.children.length);
      const collapsed = !forceExpand && state.paraCollapsed.has(n.id);
      const chevHtml = hasKids
        ? `<button type="button" class="zl-pt-chev" data-act="pt-toggle" data-node-id="${escAttr(n.id)}" aria-expanded="${collapsed ? 'false' : 'true'}" aria-label="${collapsed ? 'Expand' : 'Collapse'} ${escAttr(n.name)}">${collapsed ? '▸' : '▾'}</button>`
        : '<span class="zl-pt-chev-spacer" aria-hidden="true">·</span>';
      const thruHtml = n.thru
        ? `<span class="zl-pt-badge zl-pt-badge-thru">THRU ${escHtml(n.thru)}</span>`
        : '';
      const gotoHtml = n.kind === 'goto'
        ? '<span class="zl-pt-badge zl-pt-badge-goto" title="Unconditional GO TO transfer">GO TO</span>'
        : '';
      const recHtml = n.recursive
        ? '<span class="zl-pt-badge zl-pt-badge-rec" title="Recursive cycle detected">↻ recursive</span>'
        : '';
      const fallHtml = n.fallthrough
        ? `<span class="zl-pt-badge zl-pt-badge-fall" title="Falls through into next paragraph">↳ ${escHtml(n.fallthrough)}</span>`
        : '';
      const cxCls = n.complexity > 10 ? ' is-high' : (n.complexity >= 6 ? ' is-med' : '');
      const cxHtml = n.complexity > 0
        ? `<span class="zl-pt-cx${cxCls}" title="Cyclomatic complexity">cx ${escHtml(String(n.complexity))}</span>`
        : '';
      const lineHtml = n.line > 0
        ? `<span class="zl-pt-line">L${escHtml(String(n.line))}</span>`
        : '';
      const rowCls = `zl-pt-row${n.depth === 0 ? ' is-root' : ''}`;
      const kidsHtml = hasKids
        ? `<ul class="zl-pt-children" role="group"${collapsed ? ' hidden' : ''}>${renderParaTreeListHtml(n.children, forceExpand)}</ul>`
        : '';
      return (
        `<li class="zl-pt-item" role="treeitem" aria-expanded="${hasKids ? (collapsed ? 'false' : 'true') : 'false'}">`
        + `<div class="${rowCls}">${chevHtml}`
        + `<button type="button" class="zl-pt-jump" data-act="pt-jump" data-line="${escAttr(String(n.line || 1))}" data-para="${escAttr(n.name)}">${escHtml(n.name)}</button>`
        + `${thruHtml}${gotoHtml}${recHtml}${fallHtml}${cxHtml}${lineHtml}</div>`
        + `${kidsHtml}</li>`
      );
    }).join('');
  }

  function renderParaTreeModal() {
    if (!elPtBody || !elPtSub || !elPtFile) return;
    elPtFile.textContent = state.paraName || baseName(state.paraPath) || 'COBOL';
    const tree = state.paraTree;
    if (!tree || !tree.paraCount) {
      elPtSub.textContent = '0 paragraphs · 0 call edges · max cx 0';
      elPtBody.innerHTML = '<div class="zl-intel-empty">No COBOL paragraphs found in this file.</div>';
      return;
    }
    elPtSub.textContent = `${tree.paraCount} paragraphs · ${tree.edgeCount} call edges · max cx ${tree.maxComplexity}`;
    const q = state.paraFilter.trim();
    const visibleRoots = filterParaNodes(tree.roots, q);
    if (!visibleRoots.length) {
      elPtBody.innerHTML = `<div class="zl-intel-empty">No paragraphs match “${escHtml(q)}”.</div>`;
      return;
    }
    const truncNote = tree.truncated
      ? '<div class="zl-df-notice">Large call tree truncated at node limit; use filter to focus on specific paragraphs.</div>'
      : '';
    elPtBody.innerHTML = `${truncNote}<ul class="zl-pt-list" role="tree" aria-label="Paragraph call tree">${renderParaTreeListHtml(visibleRoots, Boolean(q))}</ul>`;
  }

  function collectAllBranchIds(nodes, out = []) {
    for (const n of nodes || []) {
      if (n.children && n.children.length) {
        out.push(n.id);
        collectAllBranchIds(n.children, out);
      }
    }
    return out;
  }

  // ---------- Feature 3: Field-Level Data Flow ----------
  function escapeRegex(s) {
    return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }

  function findWordInText(upperText, nameUp) {
    const re = new RegExp(`(?<![A-Z0-9-])${escapeRegex(nameUp)}(?![A-Z0-9-])`);
    const m = re.exec(upperText);
    return m ? m.index : -1;
  }

  function classifyOfflineStatement(upperText, matchedName, is88) {
    const t = upperText.trim();
    const idx = findWordInText(t, matchedName);

    // EXEC SQL (only SELECT/FETCH/VALUES ... INTO :var writes to host vars;
    // INSERT INTO / MERGE INTO / WHERE :var are reads)
    if (/\bEXEC\s+SQL\b/.test(t) || /:[A-Z][A-Z0-9-]*/.test(t)) {
      if (!/\b(?:INSERT|MERGE)\s+INTO\b/.test(t)) {
        const intoM = /\bINTO\b\s+([\s\S]*?)(?=\b(?:FROM|WHERE|GROUP|ORDER|HAVING|FOR|WITH|END-EXEC)\b|$)/.exec(t);
        if (intoM && /:[A-Z][A-Z0-9-]*/.test(intoM[1]) && findWordInText(intoM[1], matchedName) >= 0) {
          return { role: 'write', op: 'SQL INTO', sql: true };
        }
      }
      return { role: 'read', op: 'EXEC SQL', sql: true };
    }

    // CALL ... USING
    if (/\bCALL\b/.test(t) && /\bUSING\b/.test(t)) {
      const callM = /\bCALL\s+['"]?([A-Z0-9@#$_-]+)['"]?/.exec(t);
      return { role: 'pass', op: 'CALL USING', callTarget: callM ? callM[1] : '' };
    }

    // SET <x> TO ...
    if (/^\s*SET\b/.test(t)) {
      const toIdx = t.search(/\bTO\b/);
      if (toIdx < 0 || idx < toIdx) return { role: 'write', op: 'SET' };
      return { role: 'read', op: 'SET' };
    }

    // INITIALIZE / ACCEPT
    if (/^\s*INITIALIZE\b/.test(t)) return { role: 'write', op: 'INITIALIZE' };
    if (/^\s*ACCEPT\b/.test(t)) return { role: 'write', op: 'ACCEPT' };

    // MOVE <src> TO <dst>
    if (/\bMOVE\b/.test(t)) {
      const toIdx = t.search(/\bTO\b/);
      if (toIdx >= 0 && idx > toIdx) return { role: 'write', op: 'MOVE' };
      return { role: 'read', op: 'MOVE' };
    }

    // COMPUTE <dst> = <expr>
    if (/\bCOMPUTE\b/.test(t)) {
      const eqIdx = t.indexOf('=');
      if (eqIdx >= 0 && idx < eqIdx) return { role: 'write', op: 'COMPUTE' };
      return { role: 'read', op: 'COMPUTE' };
    }

    // Arithmetic verbs
    const arithM = /\b(ADD|SUBTRACT|MULTIPLY|DIVIDE)\b/.exec(t);
    if (arithM) {
      const verb = arithM[1];
      const givIdx = t.search(/\bGIVING\b/);
      if (givIdx >= 0) {
        return { role: idx > givIdx ? 'write' : 'read', op: verb };
      }
      const tgtIdx = t.search(/\b(?:TO|FROM|INTO|BY)\b/);
      if (tgtIdx >= 0 && idx > tgtIdx) {
        return { role: 'write', op: verb };
      }
      return { role: 'read', op: verb };
    }

    // STRING / UNSTRING
    if (/\b(UNSTRING|STRING)\b/.test(t)) {
      const verb = /\bUNSTRING\b/.test(t) ? 'UNSTRING' : 'STRING';
      const intoIdx = t.search(/\bINTO\b/);
      if (intoIdx >= 0 && idx > intoIdx) return { role: 'write', op: verb };
      return { role: 'read', op: verb };
    }

    // Conditionals
    const condM = /\b(IF|WHEN|EVALUATE|UNTIL|SEARCH)\b/.exec(t);
    if (condM) {
      return { role: 'cond', op: condM[1] };
    }

    if (/\bDISPLAY\b/.test(t)) return { role: 'read', op: 'DISPLAY' };
    if (/\bWRITE\b/.test(t)) return { role: 'read', op: 'WRITE' };
    if (/\bREAD\b/.test(t)) return { role: 'write', op: 'READ' };

    return { role: is88 ? 'cond' : 'read', op: is88 ? 'COND' : 'REF' };
  }

  function analyzeClientDataFlow(lines, fieldName, path = '', symbolMap = null, startLine = 1) {
    const fieldUp = String(fieldName || '').trim().toUpperCase();
    const normPath = normalizePath(path);
    const list = Array.isArray(lines) ? lines : [];
    const baseLine = Number(startLine) || 1;
    const syms = symbolMap || extractClientSymbols(list, normPath, baseLine).symbols;
    const def = syms[fieldUp] || null;

    // Collect related names: target + 88-level conditions + parent (if target is 88) + REDEFINES aliases
    const relatedSet = new Set([fieldUp]);
    if (def) {
      if (Array.isArray(def.conditions)) {
        for (const c of def.conditions) {
          if (c.name) relatedSet.add(c.name.toUpperCase());
        }
      }
      if (formatLevel(def.level) === '88' && def.parent) {
        relatedSet.add(def.parent.toUpperCase());
      }
      if (def.redefines) {
        relatedSet.add(def.redefines.toUpperCase());
      }
    }
    for (const s of Object.values(syms)) {
      if (s.redefines && s.redefines === fieldUp) relatedSet.add(s.name);
    }
    const relatedNames = [...relatedSet];

    const events = [];
    const counts = { writes: 0, reads: 0, conds: 0, passes: 0 };
    const boundaries = [];
    const boundaryKeys = new Set();

    const addBoundary = (b) => {
      const key = `${b.kind}::${b.target || b.label}`;
      if (boundaryKeys.has(key)) return;
      boundaryKeys.add(key);
      boundaries.push(b);
    };

    if (def) {
      const secUp = String(def.section || '').toUpperCase();
      if (secUp === 'LINKAGE') {
        addBoundary({ kind: 'linkage', target: def.name, path: def.path || normPath, line: def.line || 1, label: 'LINKAGE' });
      } else if (secUp === 'FILE') {
        addBoundary({ kind: 'fd', target: def.name, path: def.path || normPath, line: def.line || 1, label: 'FD' });
      }
      if (def.fromCopybook) {
        addBoundary({
          kind: 'copybook',
          target: stemOf(def.path || ''),
          path: def.path || '',
          line: def.line || 1,
          label: `Copybook ${baseName(def.path || '')}`,
        });
      }
    }

    let inProc = false;
    let curPara = '';
    const hasProcDiv = list.some((ln) => /\bPROCEDURE\s+DIVISION\b/i.test(cleanCobolLine(ln)));

    for (let i = 0; i < list.length; i += 1) {
      const cleaned = cleanCobolLine(list[i]);
      const trimmed = cleaned.trim();
      if (!trimmed) continue;
      const up = trimmed.toUpperCase();
      const lineNo = baseLine + i;

      if (!inProc) {
        if (/\bPROCEDURE\s+DIVISION\b/.test(up)) {
          inProc = true;
          continue;
        }
        if (hasProcDiv) continue;
      }

      // Track paragraph headers in PROCEDURE DIVISION
      const paraM = /^([A-Z0-9][A-Z0-9-]*)(?:\s+SECTION)?\.\s*$/.exec(up);
      if (paraM && !COBOL_KEYWORDS.has(paraM[1])) {
        curPara = paraM[1];
        continue;
      }

      // Match any related name on this line
      let matched = '';
      for (const rn of relatedNames) {
        if (findWordInText(up, rn) >= 0) {
          matched = rn;
          break;
        }
      }
      if (!matched) continue;

      const is88Match = Boolean(syms[matched] && formatLevel(syms[matched].level) === '88');
      const cls = classifyOfflineStatement(up, matched, is88Match);

      if (cls.role === 'write') counts.writes += 1;
      else if (cls.role === 'cond') counts.conds += 1;
      else if (cls.role === 'pass') counts.passes += 1;
      else counts.reads += 1;

      if (cls.callTarget) {
        const tgtPath = findFilePathByName(cls.callTarget);
        addBoundary({
          kind: 'call',
          target: cls.callTarget,
          path: tgtPath,
          line: lineNo,
          label: `CALL '${cls.callTarget}' USING`,
        });
      }
      if (cls.sql) {
        addBoundary({
          kind: 'sql',
          target: 'DB2',
          path: normPath,
          line: lineNo,
          label: 'DB2 SQL',
        });
      }

      // Extract peer variables on this line
      const tokens = up.match(/[A-Z][A-Z0-9-]*/g) || [];
      const peers = [];
      const peerSeen = new Set();
      for (const tok of tokens) {
        if (tok === fieldUp || tok === matched || peerSeen.has(tok) || COBOL_KEYWORDS.has(tok)) continue;
        if (syms[tok]) {
          peerSeen.add(tok);
          peers.push(tok);
          if (peers.length >= 6) break;
        }
      }

      events.push({
        line: lineNo,
        paragraph: curPara || '(top)',
        role: cls.role,
        op: cls.op,
        text: trimmed,
        peers,
      });
    }

    return {
      path: normPath,
      field: fieldUp,
      definition: def,
      relatedNames,
      events,
      boundaries,
      counts,
      truncated: false,
      source: 'client',
    };
  }

  function normalizeDataFlowPayload(raw, fallbackPath, fallbackField) {
    const events = Array.isArray(raw?.events)
      ? raw.events.map((ev) => ({
        line: Number(ev?.line) || 0,
        paragraph: String(ev?.paragraph || ''),
        role: ['write', 'read', 'cond', 'pass'].includes(String(ev?.role || '').toLowerCase())
          ? String(ev.role).toLowerCase()
          : 'read',
        op: String(ev?.op || ''),
        text: String(ev?.text || ''),
        peers: Array.isArray(ev?.peers) ? ev.peers.map((p) => String(p || '').toUpperCase()).filter(Boolean) : [],
      }))
      : [];

    const derivedCounts = { writes: 0, reads: 0, conds: 0, passes: 0 };
    for (const ev of events) {
      if (ev.role === 'write') derivedCounts.writes += 1;
      else if (ev.role === 'read') derivedCounts.reads += 1;
      else if (ev.role === 'cond') derivedCounts.conds += 1;
      else if (ev.role === 'pass') derivedCounts.passes += 1;
    }

    const rawCounts = raw?.counts && typeof raw.counts === 'object' ? raw.counts : null;
    const counts = rawCounts ? {
      writes: Number(rawCounts.writes ?? derivedCounts.writes) || 0,
      reads: Number(rawCounts.reads ?? derivedCounts.reads) || 0,
      conds: Number(rawCounts.conds ?? derivedCounts.conds) || 0,
      passes: Number(rawCounts.passes ?? derivedCounts.passes) || 0,
    } : derivedCounts;

    const boundaries = Array.isArray(raw?.boundaries)
      ? raw.boundaries.map((b) => ({
        kind: String(b?.kind || '').toLowerCase(),
        target: String(b?.target || ''),
        path: normalizePath(b?.path || ''),
        line: Number(b?.line) || 0,
        label: String(b?.label || b?.target || b?.kind || ''),
      }))
      : [];

    const defRaw = raw?.definition && typeof raw.definition === 'object' ? raw.definition : null;
    const definition = defRaw ? normalizeSymbolMap({ [defRaw.name || fallbackField]: defRaw })[String(defRaw.name || fallbackField).toUpperCase()] || null : null;

    return {
      path: normalizePath(raw?.path || fallbackPath || ''),
      field: String(raw?.field || fallbackField || '').toUpperCase(),
      definition,
      relatedNames: Array.isArray(raw?.relatedNames)
        ? raw.relatedNames.map((n) => String(n || '').toUpperCase()).filter(Boolean)
        : [],
      events,
      boundaries,
      counts,
      truncated: Boolean(raw?.truncated),
      source: raw?.source || 'live',
    };
  }

  async function fetchDataFlow(path, field, lines = null, startLine = 1) {
    ensureCacheFresh();
    const normPath = normalizePath(path);
    const fieldUp = String(field || '').trim().toUpperCase();
    const key = `${normPath}::${fieldUp}`;

    const cached = lruGet(state.dataflowCache, key);
    if (cached && (cached.source === 'live' || !getServer()?.sourceDataflow)) {
      return cached;
    }

    const server = getServer();
    if (server && server.sourceDataflow === true && normPath && fieldUp) {
      const url = `/api/source/dataflow?path=${encodeURIComponent(normPath)}&field=${encodeURIComponent(fieldUp)}`;
      try {
        const raw = await fetchJson(url);
        if (raw && typeof raw === 'object' && Array.isArray(raw.events)) {
          const normalized = normalizeDataFlowPayload({ ...raw, source: 'live' }, normPath, fieldUp);
          lruSet(state.dataflowCache, key, normalized, MAX_DATAFLOW_CACHE);
          return normalized;
        }
      } catch {
        /* fall back to client-side scanner */
      }
    }

    const symEntry = getCachedSymbolsSync(normPath, lines, startLine);
    const fallback = analyzeClientDataFlow(lines || [], fieldUp, normPath, symEntry?.symbols || null, startLine);
    lruSet(state.dataflowCache, key, fallback, MAX_DATAFLOW_CACHE);
    return fallback;
  }

  function populateFieldDatalist(path, lines, startLine) {
    if (!elDfDatalist) return;
    const entry = getCachedSymbolsSync(path, lines, startLine);
    const names = entry && entry.symbols ? Object.keys(entry.symbols).sort() : [];
    elDfDatalist.innerHTML = names.slice(0, 400).map((n) => `<option value="${escAttr(n)}"></option>`).join('');
  }

  function getFilteredDataFlowEvents() {
    const events = state.dfData?.events || [];
    if (state.dfRoleFilter === 'all') return events;
    return events.filter((ev) => ev.role === state.dfRoleFilter);
  }

  function syncDataFlowHighlights() {
    if (!state.dfOpen || !state.dfHighlightsOn) {
      setViewerFlowHighlights([]);
      return;
    }
    const vm = getViewerMeta();
    if (!vm || !vm.open || !state.dfPath || vm.path !== state.dfPath) {
      setViewerFlowHighlights([]);
      return;
    }
    const visible = getFilteredDataFlowEvents();
    setViewerFlowHighlights(visible.map((ev) => ({ line: ev.line, role: ev.role })));
  }

  function renderDataFlowTrail() {
    if (!elDfTrail) return;
    if (!state.dfTrail.length) {
      elDfTrail.hidden = true;
      elDfTrail.innerHTML = '';
      return;
    }
    elDfTrail.hidden = false;
    const prev = state.dfTrail[state.dfTrail.length - 1];
    const crumbs = state.dfTrail.slice(-4).map((f) => `<span>${escHtml(f)}</span>`).join('<span class="zl-df-trail-sep">→</span>');
    elDfTrail.innerHTML = (
      `<button type="button" class="zl-intel-btn" data-act="df-back" title="Back to ${escAttr(prev)}">← Back</button>`
      + `<span class="zl-df-trail-sep"></span>${crumbs}`
      + `<span class="zl-df-trail-sep">→</span><span class="zl-df-trail-cur">${escHtml(state.dfField)}</span>`
    );
  }

  function renderDataFlowPanel() {
    if (!elDfScroll || !elDfFile || !elDfSub) return;
    elDfFile.textContent = state.dfName || baseName(state.dfPath) || 'COBOL';
    if (elDfInput && elDfInput.value.toUpperCase() !== state.dfField) {
      elDfInput.value = state.dfField;
    }
    if (elDfHlBtn) {
      elDfHlBtn.setAttribute('aria-pressed', state.dfHighlightsOn ? 'true' : 'false');
    }
    const impactOk = isFieldImpactAvailable();
    if (elDfNewPicInput) elDfNewPicInput.hidden = !impactOk;
    if (elDfImpactBtn) elDfImpactBtn.hidden = !impactOk;
    renderDataFlowTrail();

    if (!state.dfField) {
      elDfSub.textContent = 'Select or type a COBOL data item to trace';
      const vs = getViewerState();
      const entry = getCachedSymbolsSync(state.dfPath, vs?.lines || null, vs?.startLine || 1);
      const topNames = entry && entry.symbols
        ? Object.keys(entry.symbols).filter((k) => formatLevel(entry.symbols[k].level) !== '88').slice(0, 18)
        : [];
      const picksHtml = topNames.length
        ? `<div class="zl-df-quick-picks">${topNames.map((n) => `<button type="button" class="zl-df-peer" data-act="df-pick" data-field="${escAttr(n)}">${escHtml(n)}</button>`).join('')}</div>`
        : '';
      elDfScroll.innerHTML = `<div class="zl-intel-empty">Enter any COBOL field name above to trace every write, read, check, and boundary.${picksHtml}</div>`;
      setViewerFlowHighlights([]);
      return;
    }

    if (state.dfLoading) {
      elDfSub.textContent = `Tracing ${state.dfField}…`;
      elDfScroll.innerHTML = `<div class="zl-intel-empty">Tracing data flow for <strong>${escHtml(state.dfField)}</strong>…</div>`;
      return;
    }

    const data = state.dfData;
    if (!data) {
      elDfSub.textContent = state.dfField;
      elDfScroll.innerHTML = `<div class="zl-intel-empty">${escHtml(state.dfError || 'No data flow information available.')}</div>`;
      setViewerFlowHighlights([]);
      return;
    }

    const c = data.counts || { writes: 0, reads: 0, conds: 0, passes: 0 };
    const total = data.events.length;
    elDfSub.textContent = `${data.field} · ${total} events (${c.writes}W / ${c.reads}R / ${c.conds}C / ${c.passes}P)`;

    let html = '';

    // 1. Field definition banner
    const def = data.definition;
    if (def) {
      const lvl = formatLevel(def.level);
      const is88 = lvl === '88';
      const locPath = def.path || data.path;
      const locLabel = locPath ? `${locPath}${def.line ? ` L${def.line}` : ''}` : (def.line ? `L${def.line}` : '');
      const metaChips = [];
      if (def.parent) metaChips.push(`<span class="zl-itip-meta-chip">in ${escHtml(def.parent)}</span>`);
      if (def.redefines) metaChips.push(`<span class="zl-itip-meta-chip is-redef">REDEFINES ${escHtml(def.redefines)}</span>`);
      if (def.occurs) metaChips.push(`<span class="zl-itip-meta-chip is-occurs">OCCURS ${escHtml(def.occurs)}</span>`);
      if (def.value) metaChips.push(`<span class="zl-itip-meta-chip is-val">VALUE ${escHtml(def.value)}</span>`);
      const condsHtml = Array.isArray(def.conditions) && def.conditions.length
        ? `<div class="zl-itip-conds">${def.conditions.slice(0, 12).map((cd) => (
          `<span class="zl-itip-cond-pill">88 ${escHtml(cd.name)} <span class="zl-itip-cond-eq">=</span> ${escHtml(cd.value || '—')}</span>`
        )).join('')}</div>`
        : '';
      html += (
        `<div class="zl-df-def-banner" data-role="df-def">`
        + `<div class="zl-df-def-top">`
        + (lvl ? `<span class="zl-itip-lvl${is88 ? ' is-88' : ''}">${escHtml(lvl)}</span>` : '')
        + `<span class="zl-itip-name">${escHtml(def.name)}</span>`
        + (def.pic ? `<span class="zl-itip-pic">PIC ${escHtml(def.pic)}</span>` : '')
        + (def.usage ? `<span class="zl-itip-usage">${escHtml(def.usage)}</span>` : '')
        + (def.section ? `<span class="zl-itip-sec">${escHtml(def.section)}</span>` : '')
        + (locLabel ? `<button type="button" class="zl-df-def-loc" data-act="df-def-jump" data-path="${escAttr(locPath)}" data-line="${escAttr(String(def.line || 1))}">${escHtml(locLabel)}</button>` : '')
        + `</div>`
        + (metaChips.length ? `<div class="zl-itip-meta">${metaChips.join('')}</div>` : '')
        + condsHtml
        + `</div>`
      );
    } else {
      html += `<div class="zl-df-def-banner" data-role="df-def"><div class="zl-df-def-top"><span class="zl-itip-name">${escHtml(data.field)}</span><span class="zl-itip-origin">Definition not found in local DATA DIVISION</span></div></div>`;
    }

    // 2. Cross-boundary chips
    if (Array.isArray(data.boundaries) && data.boundaries.length) {
      const chips = data.boundaries.map((b, idx) => (
        `<button type="button" class="zl-df-bchip" data-act="df-boundary" data-bidx="${idx}" data-bkind="${escAttr(b.kind)}">${escHtml(b.label || b.target || b.kind)}</button>`
      )).join('');
      html += `<div class="zl-df-boundaries" data-role="df-boundaries">${chips}</div>`;
    }

    // 3. Role filter pills
    const pills = [
      { key: 'all', label: `All (${total})` },
      { key: 'write', label: `Writes (${c.writes})` },
      { key: 'read', label: `Reads (${c.reads})` },
      { key: 'cond', label: `Checks (${c.conds})` },
      { key: 'pass', label: `Passed (${c.passes})` },
    ];
    html += `<div class="zl-df-filters" data-role="df-filters">${pills.map((p) => (
      `<button type="button" class="zl-df-fpill" data-act="df-filter" data-role-filter="${escAttr(p.key)}" aria-pressed="${state.dfRoleFilter === p.key ? 'true' : 'false'}">${escHtml(p.label)}</button>`
    )).join('')}</div>`;

    if (data.truncated) {
      html += '<div class="zl-df-notice">Results truncated to keep trace responsive.</div>';
    }

    // 4. Chronological timeline
    const visibleEvents = getFilteredDataFlowEvents();
    if (!visibleEvents.length) {
      html += `<div class="zl-intel-empty">No ${state.dfRoleFilter === 'all' ? '' : `${escHtml(state.dfRoleFilter)} `}events found for <strong>${escHtml(data.field)}</strong>.</div>`;
    } else {
      const roleLabels = { write: 'WRITE', read: 'READ', cond: 'CHECK', pass: 'PASS' };
      const itemsHtml = visibleEvents.map((ev) => {
        const peersHtml = Array.isArray(ev.peers) && ev.peers.length
          ? `<div class="zl-df-peers"><span class="zl-df-peers-lbl">Peers:</span>${ev.peers.map((p) => (
            `<button type="button" class="zl-df-peer" data-act="df-peer" data-field="${escAttr(p)}">${escHtml(p)}</button>`
          )).join('')}</div>`
          : '';
        return (
          `<div class="zl-df-ev is-${escAttr(ev.role)}">`
          + `<div class="zl-df-ev-hdr">`
          + `<button type="button" class="zl-df-line-btn" data-act="df-jump" data-line="${escAttr(String(ev.line || 1))}">L${escHtml(String(ev.line || 1))}</button>`
          + `<span class="zl-df-role is-${escAttr(ev.role)}">${escHtml(roleLabels[ev.role] || ev.role.toUpperCase())}</span>`
          + (ev.op ? `<span class="zl-df-op">${escHtml(ev.op)}</span>` : '')
          + (ev.paragraph ? `<span class="zl-df-para">${escHtml(ev.paragraph)}</span>` : '')
          + `</div>`
          + `<pre class="zl-df-code">${escHtml(ev.text)}</pre>`
          + peersHtml
          + `</div>`
        );
      }).join('');
      html += `<div class="zl-df-timeline" data-role="df-timeline">${itemsHtml}</div>`;
    }

    elDfScroll.innerHTML = html;
    syncDataFlowHighlights();
  }

  async function loadAndRenderDataFlow(field, opts = {}) {
    const fieldUp = String(field || '').trim().toUpperCase();
    const vs = getViewerState();
    const path = normalizePath(opts.path || state.dfPath || vs?.path || '');
    state.dfPath = path;
    state.dfName = String(opts.name || vs?.name || baseName(path) || '');
    state.dfField = fieldUp;
    state.dfRoleFilter = 'all';
    state.dfError = '';

    const lines = Array.isArray(opts.lines) ? opts.lines : (vs && vs.path === path ? vs.lines : (vs && vs.splitPath === path ? vs.splitLines : []));
    const startLine = Number(opts.startLine) || (vs && vs.path === path ? vs.startLine : 1);

    populateFieldDatalist(path, lines, startLine);

    if (!fieldUp) {
      state.dfData = null;
      state.dfLoading = false;
      renderDataFlowPanel();
      return null;
    }

    const reqSeq = ++state.dfFetchSeq;
    state.dfLoading = true;
    state.dfData = null;
    renderDataFlowPanel();

    const data = await fetchDataFlow(path, fieldUp, lines, startLine);
    if (reqSeq !== state.dfFetchSeq) return data;
    state.dfLoading = false;
    state.dfData = data;
    renderDataFlowPanel();
    return data;
  }

  // ---------- Cross-Program Field Impact Analysis ----------
  async function fetchFieldImpact(field, newPic = '', copybook = '') {
    if (!isFieldImpactAvailable()) {
      throw new Error('Cross-program field impact requires a live Floorplan server with code viewer enabled.');
    }
    const server = getServer();
    const qs = [`field=${encodeURIComponent(field)}`];
    if (newPic) qs.push(`new_pic=${encodeURIComponent(newPic)}`);
    if (copybook) qs.push(`copybook=${encodeURIComponent(copybook)}`);
    const url = `/api/field-impact?${qs.join('&')}`;
    if (typeof window !== 'undefined' && typeof window.ZL_UTIL?.apiFetch === 'function') {
      return window.ZL_UTIL.apiFetch(url);
    }
    if (typeof fetch !== 'function') throw new Error('Fetch API not available.');
    const headers = {};
    const tok = (server && server.token !== undefined && server.token !== null && String(server.token) !== '')
      ? String(server.token)
      : (typeof window !== 'undefined' && window.FLOORPLAN_TOKEN ? String(window.FLOORPLAN_TOKEN) : '');
    if (tok) headers['X-Floorplan-Token'] = tok;
    const res = await fetch(url, { method: 'GET', headers, cache: 'no-store' });
    let payload = {};
    if (typeof res.text === 'function') {
      const txt = await res.text();
      if (txt) {
        try { payload = JSON.parse(txt); } catch { payload = { error: txt }; }
      }
    } else if (typeof res.json === 'function') {
      payload = await res.json();
    }
    if (!res.ok) throw new Error(payload?.error || `Request failed (${res.status})`);
    return payload;
  }

  function renderFiJumpBtn(path, line, label = '') {
    const p = normalizePath(path || '');
    const ln = Math.max(1, Math.floor(Number(line) || 1));
    if (!p) return '';
    const text = label || `${p}:${ln}`;
    return `<button type="button" class="zl-df-line-btn zl-fi-jump-btn" data-act="fi-jump" data-path="${escAttr(p)}" data-line="${escAttr(String(ln))}" title="Open ${escAttr(p)} at line ${ln}">${escHtml(text)}</button>`;
  }

  function renderFiUsageChips(cnt) {
    const c = cnt && typeof cnt === 'object' ? cnt : {};
    const writes = Number(c.writes) || 0;
    const reads = Number(c.reads) || 0;
    const conds = Number(c.conds) || 0;
    const passes = Number(c.passes) || 0;
    const chips = [];
    if (writes > 0) {
      chips.push(`<span class="zl-fi-usage-chip is-write">${writes} ${writes === 1 ? 'write' : 'writes'}</span>`);
    }
    if (reads > 0) {
      chips.push(`<span class="zl-fi-usage-chip is-read">${reads} ${reads === 1 ? 'read' : 'reads'}</span>`);
    }
    if (conds > 0) {
      chips.push(`<span class="zl-fi-usage-chip is-cond">${conds} ${conds === 1 ? 'condition' : 'conditions'}</span>`);
    }
    if (passes > 0) {
      chips.push(`<span class="zl-fi-usage-chip is-pass">${passes} passed</span>`);
    }
    if (!chips.length) {
      chips.push('<span class="zl-fi-usage-chip is-ref">referenced</span>');
    }
    return `<span class="zl-fi-usage-chips">${chips.join('')}</span>`;
  }

  function formatFiSubtitle(fieldName, curBytes, newBytes, deltaBytes, progsAffected, totalRisks, hasNewPic) {
    const hasCur = curBytes !== null && curBytes !== undefined;
    const hasNew = newBytes !== null && newBytes !== undefined;
    const progWord = progsAffected === 1 ? 'program' : 'programs';
    const riskWord = totalRisks === 1 ? 'risk' : 'risks';

    if (hasCur && hasNew && newBytes !== curBytes) {
      const deltaStr = `${deltaBytes >= 0 ? '+' : ''}${deltaBytes}B`;
      return `Resizing ${fieldName} from ${curBytes} → ${newBytes} bytes (${deltaStr}) affects ${progsAffected} ${progWord} with ${totalRisks} ${riskWord}`;
    }
    if (hasNewPic && hasCur && hasNew) {
      return `Keeping ${fieldName} at ${curBytes} bytes affects ${progsAffected} ${progWord} with ${totalRisks} ${riskWord}`;
    }
    if (hasCur) {
      return totalRisks > 0
        ? `${fieldName} (${curBytes}B) is used across ${progsAffected} ${progWord} with ${totalRisks} ${riskWord}`
        : `${fieldName} (${curBytes}B) is used across ${progsAffected} ${progWord}`;
    }
    return totalRisks > 0
      ? `${fieldName} is used across ${progsAffected} ${progWord} with ${totalRisks} ${riskWord}`
      : `${fieldName} is used across ${progsAffected} ${progWord}`;
  }

  function renderFieldImpactPanel() {
    if (!elFiScroll || !elFiBadge || !elFiSub) return;
    elFiBadge.textContent = state.fiField || 'FIELD';
    if (elFiFieldInput && elFiFieldInput.value.toUpperCase() !== state.fiField) {
      elFiFieldInput.value = state.fiField;
    }
    if (elFiNewPicInput && elFiNewPicInput.value !== state.fiNewPic) {
      elFiNewPicInput.value = state.fiNewPic;
    }
    if (elFiCopyInput && elFiCopyInput.value !== state.fiCopybook) {
      elFiCopyInput.value = state.fiCopybook;
    }

    if (!state.fiField) {
      elFiSub.textContent = 'See how resizing a field affects record layouts, programs, JCL, DB2, and screens';
      elFiScroll.innerHTML = '<div class="zl-intel-empty">Enter a field name and optional <strong>New size (PIC)</strong> above, then click <strong>Check Impact</strong>.</div>';
      return;
    }
    if (state.fiLoading) {
      elFiSub.textContent = `Checking impact for ${state.fiField}…`;
      elFiScroll.innerHTML = `<div class="zl-intel-empty">Checking impact for <strong>${escHtml(state.fiField)}</strong>…</div>`;
      return;
    }
    if (state.fiError) {
      elFiSub.textContent = state.fiField;
      elFiScroll.innerHTML = `<div class="zl-fi-error" role="alert"><strong>Impact check failed:</strong> ${escHtml(state.fiError)}</div>`;
      return;
    }
    const data = state.fiData;
    if (!data) {
      elFiSub.textContent = state.fiField;
      elFiScroll.innerHTML = '<div class="zl-intel-empty">No field impact data available.</div>';
      return;
    }

    const curBytes = data.oldBytes ?? data.currentSize;
    const newBytes = data.newBytes ?? data.newSize;
    const deltaBytes = data.deltaBytes ?? data.sizeDelta ?? 0;
    const summary = data.summary || {};
    const severity = String(summary.severity || 'none').toLowerCase();
    const offsetShifts = Array.isArray(data.offsetShifts) ? data.offsetShifts : [];
    const redefinesRisks = Array.isArray(data.redefinesRisks) ? data.redefinesRisks : [];
    const truncationRisks = Array.isArray(data.truncationRisks) ? data.truncationRisks : [];
    const linkageHops = Array.isArray(data.linkageHops) ? data.linkageHops : [];
    const jclMismatches = Array.isArray(data.jclRisks) ? data.jclRisks : (Array.isArray(data.jclMismatches) ? data.jclMismatches : []);
    const db2Mismatches = Array.isArray(data.ddlRisks) ? data.ddlRisks : (Array.isArray(data.db2Mismatches) ? data.db2Mismatches : []);
    const bmsMismatches = Array.isArray(data.bmsRisks) ? data.bmsRisks : (Array.isArray(data.bmsMismatches) ? data.bmsMismatches : []);
    const programs = Array.isArray(data.programs) ? data.programs : [];
    const directRefs = Array.isArray(data.references) ? data.references : [];

    const sizeLabel = curBytes !== null && curBytes !== undefined
      ? (newBytes !== null && newBytes !== undefined && newBytes !== curBytes
        ? `${curBytes}B → ${newBytes}B (${deltaBytes >= 0 ? '+' : ''}${deltaBytes}B)`
        : `${curBytes}B`)
      : '—';
    const progsAffected = summary.programsAffected ?? programs.length;
    const totalRisks = summary.totalRisks ?? (redefinesRisks.length + truncationRisks.length + jclMismatches.length + db2Mismatches.length + bmsMismatches.length);
    const hasNewPic = Boolean(state.fiNewPic || data.newPic);
    elFiSub.textContent = formatFiSubtitle(
      data.field || state.fiField,
      curBytes,
      newBytes,
      deltaBytes,
      progsAffected,
      totalRisks,
      hasNewPic,
    );

    let html = `
      <div class="zl-fi-summary" data-role="fi-summary">
        <div class="zl-fi-kpi"><span class="zl-fi-kpi-lbl">Severity</span><strong class="zl-fi-sev is-${escAttr(severity)}">${escHtml(severity.toUpperCase())}</strong></div>
        <div class="zl-fi-kpi"><span class="zl-fi-kpi-lbl">Field size</span><strong class="zl-mono">${escHtml(sizeLabel)}</strong></div>
        <div class="zl-fi-kpi"><span class="zl-fi-kpi-lbl">Layout shifts</span><strong class="zl-mono">${offsetShifts.length}</strong></div>
        <div class="zl-fi-kpi"><span class="zl-fi-kpi-lbl">Risks</span><strong class="zl-mono">${totalRisks}</strong></div>
      </div>
    `;

    if (offsetShifts.length) {
      html += `
        <section class="zl-fi-sec" data-role="fi-shifts">
          <h3>Layout shifts (${offsetShifts.length})</h3>
          <div class="zl-fi-list">
            ${offsetShifts.slice(0, 40).map((sh) => {
              const name = sh.field || sh.item || sh.name || '—';
              const rec = sh.record || sh.copybook || '';
              const oldOff = sh.oldOffset ?? sh.fromOffset ?? 0;
              const newOff = sh.newOffset ?? sh.toOffset ?? 0;
              const delta = sh.deltaBytes ?? (newOff - oldOff);
              return `<div class="zl-fi-row">
                <div class="zl-fi-row-main">
                  <span class="zl-mono zl-fi-name">${escHtml(name)}</span>
                  ${rec ? `<span class="zl-itip-meta-chip">${escHtml(rec)}</span>` : ''}
                  <span class="zl-mono zl-fi-delta">${oldOff}B → ${newOff}B (${delta >= 0 ? '+' : ''}${delta}B)</span>
                </div>
                ${renderFiJumpBtn(sh.path, sh.line)}
              </div>`;
            }).join('')}
          </div>
        </section>
      `;
    }

    if (redefinesRisks.length) {
      html += `
        <section class="zl-fi-sec" data-role="fi-redefines">
          <h3>REDEFINES overlaps (${redefinesRisks.length})</h3>
          <div class="zl-fi-list">
            ${redefinesRisks.slice(0, 30).map((rk) => {
              const sev = String(rk.severity || 'high').toLowerCase();
              const msg = rk.message || `${rk.redefinesItem || rk.item || 'REDEFINES'} overlaps ${rk.targetItem || rk.redefinedBy || 'base item'}`;
              return `<div class="zl-fi-row is-risk">
                <div class="zl-fi-row-main">
                  <span class="zl-fi-sev-pill is-${escAttr(sev)}">${escHtml(sev.toUpperCase())}</span>
                  <span>${escHtml(msg)}</span>
                </div>
                ${renderFiJumpBtn(rk.path, rk.line)}
              </div>`;
            }).join('')}
          </div>
        </section>
      `;
    }

    if (truncationRisks.length || linkageHops.length) {
      const combined = [...truncationRisks, ...linkageHops];
      html += `
        <section class="zl-fi-sec" data-role="fi-truncations">
          <h3>Truncation &amp; call risks (${combined.length})</h3>
          <div class="zl-fi-list">
            ${combined.slice(0, 40).map((rk) => {
              const sev = String(rk.severity || 'high').toLowerCase();
              const msg = rk.message || `${rk.sourceField || rk.caller || ''} → ${rk.targetField || rk.callee || ''}`;
              return `<div class="zl-fi-row is-risk">
                <div class="zl-fi-row-main">
                  <span class="zl-fi-sev-pill is-${escAttr(sev)}">${escHtml(sev.toUpperCase())}</span>
                  <span>${escHtml(msg)}</span>
                </div>
                ${renderFiJumpBtn(rk.path, rk.line || rk.callLine)}
              </div>`;
            }).join('')}
          </div>
        </section>
      `;
    }

    const boundaryMismatches = [
      ...jclMismatches.map((m) => ({ kind: 'JCL', item: m })),
      ...db2Mismatches.map((m) => ({ kind: 'DB2', item: m })),
      ...bmsMismatches.map((m) => ({ kind: 'BMS', item: m })),
    ];
    if (boundaryMismatches.length) {
      html += `
        <section class="zl-fi-sec" data-role="fi-boundaries">
          <h3>JCL, DB2 &amp; screen mismatches (${boundaryMismatches.length})</h3>
          <div class="zl-fi-list">
            ${boundaryMismatches.slice(0, 40).map(({ kind, item }) => {
              const sev = String(item.severity || 'high').toLowerCase();
              const msg = item.message || `${item.table || item.map || item.ddName || ''} ${item.column || item.field || ''}`.trim();
              return `<div class="zl-fi-row is-risk">
                <div class="zl-fi-row-main">
                  <span class="zl-itip-meta-chip">${escHtml(kind)}</span>
                  <span class="zl-fi-sev-pill is-${escAttr(sev)}">${escHtml(sev.toUpperCase())}</span>
                  <span>${escHtml(msg)}</span>
                </div>
                ${renderFiJumpBtn(item.path || item.file, item.line)}
              </div>`;
            }).join('')}
          </div>
        </section>
      `;
    }

    if (programs.length || directRefs.length) {
      html += `
        <section class="zl-fi-sec" data-role="fi-references">
          <h3>Programs using this field (${programs.length || directRefs.length})</h3>
          <div class="zl-fi-list">
            ${programs.map((pg) => {
              const refs = Array.isArray(pg.references) ? pg.references : [];
              const refChips = refs.slice(0, 8).map((ev) => renderFiJumpBtn(pg.path, ev.line, `L${ev.line}`)).join('');
              return `<div class="zl-fi-prog-card">
                <div class="zl-fi-prog-hdr">
                  <div class="zl-fi-row-main">
                    <span class="zl-mono zl-fi-name">${escHtml(pg.program || baseName(pg.path))}</span>
                    <span class="zl-itip-origin">${escHtml(pg.path || '')}</span>
                  </div>
                  ${renderFiUsageChips(pg.counts)}
                </div>
                <div class="zl-fi-ref-chips">
                  ${refChips || renderFiJumpBtn(pg.path, 1, 'Open source')}
                </div>
              </div>`;
            }).join('')}
            ${!programs.length ? directRefs.slice(0, 40).map((rf) => `
              <div class="zl-fi-row">
                <div class="zl-fi-row-main">
                  <span class="zl-mono zl-fi-name">${escHtml(rf.program || baseName(rf.path || rf.file || ''))}</span>
                  <span>${escHtml(rf.text || rf.role || rf.op || '')}</span>
                </div>
                ${renderFiJumpBtn(rf.path || rf.file, rf.line)}
              </div>
            `).join('') : ''}
          </div>
        </section>
      `;
    }

    if (!offsetShifts.length && !redefinesRisks.length && !truncationRisks.length && !boundaryMismatches.length && !programs.length && !directRefs.length) {
      html += '<div class="zl-intel-empty">No layout shifts, risks, or program references detected.</div>';
    }

    elFiScroll.innerHTML = html;
  }

  async function loadAndRenderFieldImpact(field, opts = {}) {
    const fieldUp = String(field || '').trim().toUpperCase();
    const newPic = String(opts.newPic !== undefined ? opts.newPic : state.fiNewPic || '').trim();
    const copybook = String(opts.copybook !== undefined ? opts.copybook : state.fiCopybook || '').trim();
    state.fiField = fieldUp;
    state.fiNewPic = newPic;
    state.fiCopybook = copybook;
    state.fiError = '';
    if (!fieldUp) {
      state.fiData = null;
      state.fiLoading = false;
      renderFieldImpactPanel();
      return null;
    }
    const seq = ++state.fiFetchSeq;
    state.fiLoading = true;
    state.fiData = null;
    renderFieldImpactPanel();
    try {
      const data = await fetchFieldImpact(fieldUp, newPic, copybook);
      if (seq !== state.fiFetchSeq) return data;
      state.fiLoading = false;
      state.fiData = data;
      renderFieldImpactPanel();
      return data;
    } catch (err) {
      if (seq !== state.fiFetchSeq) return null;
      state.fiLoading = false;
      state.fiData = null;
      state.fiError = err?.message || 'Field impact analysis failed.';
      renderFieldImpactPanel();
      return null;
    }
  }

  // ---------- DOM Mounting & Event Delegation ----------
  let elTip = null;
  let elPtModal = null;
  let elPtDialog = null;
  let elPtFile = null;
  let elPtSub = null;
  let elPtFilter = null;
  let elPtBody = null;
  let elPtClose = null;

  let elDfModal = null;
  let elDfDialog = null;
  let elDfFile = null;
  let elDfSub = null;
  let elDfInput = null;
  let elDfNewPicInput = null;
  let elDfImpactBtn = null;
  let elDfDatalist = null;
  let elDfHlBtn = null;
  let elDfTrail = null;
  let elDfScroll = null;
  let elDfClose = null;

  let elFiModal = null;
  let elFiDialog = null;
  let elFiBadge = null;
  let elFiSub = null;
  let elFiFieldInput = null;
  let elFiNewPicInput = null;
  let elFiCopyInput = null;
  let elFiScroll = null;
  let elFiClose = null;

  function ensureDom() {
    if (elTip && elPtModal && elDfModal && elFiModal) return true;
    if (typeof document === 'undefined' || !document.body) return false;

    // 1. Floating Tooltip
    elTip = document.getElementById('zl-intel-tip');
    if (!elTip) {
      elTip = document.createElement('div');
      elTip.id = 'zl-intel-tip';
      elTip.setAttribute('role', 'dialog');
      elTip.setAttribute('aria-label', 'COBOL data item definition');
      elTip.hidden = true;
      document.body.appendChild(elTip);

      elTip.addEventListener('mouseenter', () => {
        if (state.leaveTimer) {
          clearTimeout(state.leaveTimer);
          state.leaveTimer = null;
        }
      });
      elTip.addEventListener('mouseleave', () => {
        scheduleLeaveHide();
      });
      elTip.addEventListener('click', (e) => {
        const btn = e.target && typeof e.target.closest === 'function' ? e.target.closest('button[data-act]') : null;
        if (!btn) return;
        const act = btn.dataset?.act || btn.getAttribute?.('data-act');
        if (act === 'tip-trace') {
          const fld = btn.dataset?.field || btn.getAttribute?.('data-field') || state.tipSymbol?.name || '';
          const p = state.tipPath || state.tipSymbol?.path || '';
          hideTooltip();
          openDataFlow(fld, { path: p, triggerEl: btn });
        } else if (act === 'tip-impact') {
          const fld = btn.dataset?.field || btn.getAttribute?.('data-field') || state.tipSymbol?.name || '';
          const cpy = btn.dataset?.copybook || btn.getAttribute?.('data-copybook') || '';
          hideTooltip();
          openFieldImpact(fld, { copybook: cpy, triggerEl: btn });
        } else if (act === 'tip-goto') {
          const targetPath = normalizePath(btn.dataset?.path || btn.getAttribute?.('data-path') || state.tipPath);
          const lineNo = Number(btn.dataset?.line || btn.getAttribute?.('data-line')) || 1;
          const isCopy = (btn.dataset?.copybook || btn.getAttribute?.('data-copybook')) === '1';
          hideTooltip();
          if (isCopy && targetPath && typeof window.ZL_CODE_VIEWER?.openSplit === 'function') {
            window.ZL_CODE_VIEWER.openSplit(targetPath, { line: lineNo });
          } else if (targetPath && typeof window.ZL_OPEN_CODE === 'function') {
            window.ZL_OPEN_CODE(targetPath, { line: lineNo });
          }
        }
      });
    }

    // 2. Paragraph Call Tree Modal
    elPtModal = document.getElementById('zl-para-tree-modal');
    if (!elPtModal) {
      elPtModal = document.createElement('div');
      elPtModal.id = 'zl-para-tree-modal';
      elPtModal.setAttribute('role', 'dialog');
      elPtModal.setAttribute('aria-modal', 'true');
      elPtModal.setAttribute('aria-labelledby', 'zl-pt-title');
      elPtModal.hidden = true;
      elPtModal.innerHTML = (
        '<div class="zl-intel-dialog zl-pt-dialog">'
        + '<div class="zl-intel-hdr">'
        + '<div class="zl-intel-title-wrap">'
        + '<div class="zl-intel-title-row">'
        + '<h2 class="zl-intel-title" id="zl-pt-title">Paragraph Call Tree</h2>'
        + '<span class="zl-intel-file-badge" data-role="pt-file"></span>'
        + '</div>'
        + '<div class="zl-intel-sub" data-role="pt-sub"></div>'
        + '</div>'
        + '<div class="zl-intel-controls">'
        + '<button type="button" class="zl-intel-btn" data-act="pt-expand-all">Expand all</button>'
        + '<button type="button" class="zl-intel-btn" data-act="pt-collapse-all">Collapse all</button>'
        + '<button type="button" class="zl-intel-btn zl-intel-close" data-act="pt-close" aria-label="Close paragraph call tree">×</button>'
        + '</div>'
        + '</div>'
        + '<div class="zl-pt-toolbar">'
        + '<input type="search" class="zl-intel-input zl-pt-filter" data-role="pt-filter" placeholder="Filter paragraphs…" aria-label="Filter paragraphs">'
        + '</div>'
        + '<div class="zl-pt-body" data-role="pt-body"></div>'
        + '</div>'
      );
      document.body.appendChild(elPtModal);

      elPtDialog = elPtModal.querySelector('.zl-pt-dialog');
      elPtFile = elPtModal.querySelector('[data-role="pt-file"]');
      elPtSub = elPtModal.querySelector('[data-role="pt-sub"]');
      elPtFilter = elPtModal.querySelector('[data-role="pt-filter"]');
      elPtBody = elPtModal.querySelector('[data-role="pt-body"]');
      elPtClose = elPtModal.querySelector('[data-act="pt-close"]');

      if (elPtFilter) {
        elPtFilter.addEventListener('input', () => {
          state.paraFilter = String(elPtFilter.value || '');
          renderParaTreeModal();
        });
      }

      elPtModal.addEventListener('click', (e) => {
        if (e.target === elPtModal) {
          closeParaTree(true);
          return;
        }
        const btn = e.target && typeof e.target.closest === 'function' ? e.target.closest('button[data-act]') : null;
        if (!btn) return;
        const act = btn.dataset?.act || btn.getAttribute?.('data-act');
        if (act === 'pt-close') {
          closeParaTree(true);
        } else if (act === 'pt-expand-all') {
          state.paraCollapsed.clear();
          renderParaTreeModal();
        } else if (act === 'pt-collapse-all') {
          state.paraCollapsed = new Set(collectAllBranchIds(state.paraTree?.roots || []));
          renderParaTreeModal();
        } else if (act === 'pt-toggle') {
          const nid = btn.dataset?.nodeId || btn.getAttribute?.('data-node-id') || '';
          if (nid) {
            if (state.paraCollapsed.has(nid)) state.paraCollapsed.delete(nid);
            else state.paraCollapsed.add(nid);
            renderParaTreeModal();
          }
        } else if (act === 'pt-jump') {
          const lineNo = Number(btn.dataset?.line || btn.getAttribute?.('data-line')) || 1;
          const p = state.paraPath;
          closeParaTree(false);
          if (p && typeof window.ZL_OPEN_CODE === 'function') {
            window.ZL_OPEN_CODE(p, { line: lineNo });
          }
        }
      });

      elPtModal.addEventListener('keydown', (e) => {
        if (state.paraOpen) e.stopPropagation?.();
      });
    }

    // 3. Field-Level Data Flow Modal
    elDfModal = document.getElementById('zl-dataflow-modal');
    if (!elDfModal) {
      elDfModal = document.createElement('div');
      elDfModal.id = 'zl-dataflow-modal';
      elDfModal.setAttribute('role', 'dialog');
      elDfModal.setAttribute('aria-modal', 'true');
      elDfModal.setAttribute('aria-labelledby', 'zl-df-title');
      elDfModal.hidden = true;
      elDfModal.innerHTML = (
        '<div class="zl-intel-dialog zl-df-dialog">'
        + '<div class="zl-intel-hdr">'
        + '<div class="zl-intel-title-wrap">'
        + '<div class="zl-intel-title-row">'
        + '<h2 class="zl-intel-title" id="zl-df-title">Field Data Flow</h2>'
        + '<span class="zl-intel-file-badge" data-role="df-file"></span>'
        + '</div>'
        + '<div class="zl-intel-sub" data-role="df-sub"></div>'
        + '</div>'
        + '<div class="zl-intel-controls">'
        + '<button type="button" class="zl-intel-btn" data-act="df-toggle-hl" aria-pressed="true" title="Toggle flow highlights in code viewer">Highlights</button>'
        + '<button type="button" class="zl-intel-btn zl-intel-close" data-act="df-close" aria-label="Close field data flow">×</button>'
        + '</div>'
        + '</div>'
        + '<div class="zl-df-picker-bar">'
        + '<input type="text" class="zl-intel-input zl-df-field-input" data-role="df-field-input" list="zl-df-symbols" placeholder="Field name (e.g. WS-NET-TOTAL)…" aria-label="COBOL field name">'
        + '<datalist id="zl-df-symbols"></datalist>'
        + '<button type="button" class="zl-intel-btn" data-act="df-trace-submit">Trace</button>'
        + '<input type="text" class="zl-intel-input zl-df-newpic-input" data-role="df-new-pic" placeholder="New PIC (opt.)" aria-label="New size (PIC)" hidden>'
        + '<button type="button" class="zl-intel-btn" data-act="df-impact-open" title="Check field change impact across programs" hidden>Field Impact</button>'
        + '</div>'
        + '<div class="zl-df-trail" data-role="df-trail" hidden></div>'
        + '<div class="zl-df-scroll" data-role="df-scroll"></div>'
        + '</div>'
      );
      document.body.appendChild(elDfModal);

      elDfDialog = elDfModal.querySelector('.zl-df-dialog');
      elDfFile = elDfModal.querySelector('[data-role="df-file"]');
      elDfSub = elDfModal.querySelector('[data-role="df-sub"]');
      elDfInput = elDfModal.querySelector('[data-role="df-field-input"]');
      elDfNewPicInput = elDfModal.querySelector('[data-role="df-new-pic"]');
      elDfImpactBtn = elDfModal.querySelector('[data-act="df-impact-open"]');
      elDfDatalist = elDfModal.querySelector('#zl-df-symbols');
      elDfHlBtn = elDfModal.querySelector('[data-act="df-toggle-hl"]');
      elDfTrail = elDfModal.querySelector('[data-role="df-trail"]');
      elDfScroll = elDfModal.querySelector('[data-role="df-scroll"]');
      elDfClose = elDfModal.querySelector('[data-act="df-close"]');

      if (elDfInput) {
        elDfInput.addEventListener('keydown', (e) => {
          if (e && e.key === 'Enter') {
            e.preventDefault?.();
            const nextField = String(elDfInput.value || '').trim().toUpperCase();
            if (nextField && nextField !== state.dfField) {
              if (state.dfField) state.dfTrail.push(state.dfField);
              loadAndRenderDataFlow(nextField);
            }
          }
        });
      }

      elDfModal.addEventListener('click', (e) => {
        if (e.target === elDfModal) {
          closeDataFlow(true);
          return;
        }
        const btn = e.target && typeof e.target.closest === 'function' ? e.target.closest('button[data-act]') : null;
        if (!btn) return;
        const act = btn.dataset?.act || btn.getAttribute?.('data-act');
        if (act === 'df-close') {
          closeDataFlow(true);
        } else if (act === 'df-toggle-hl') {
          state.dfHighlightsOn = !state.dfHighlightsOn;
          if (elDfHlBtn) elDfHlBtn.setAttribute('aria-pressed', state.dfHighlightsOn ? 'true' : 'false');
          syncDataFlowHighlights();
        } else if (act === 'df-trace-submit') {
          const nextField = String(elDfInput?.value || '').trim().toUpperCase();
          if (nextField) {
            if (state.dfField && state.dfField !== nextField) state.dfTrail.push(state.dfField);
            loadAndRenderDataFlow(nextField);
          }
        } else if (act === 'df-impact-open') {
          const targetField = String(elDfInput?.value || state.dfField || '').trim().toUpperCase();
          const newPic = String(elDfNewPicInput?.value || '').trim();
          openFieldImpact(targetField, { newPic, triggerEl: btn });
        } else if (act === 'df-back') {
          const prevField = state.dfTrail.pop();
          if (prevField) loadAndRenderDataFlow(prevField);
        } else if (act === 'df-filter') {
          const rf = btn.dataset?.roleFilter || btn.getAttribute?.('data-role-filter') || 'all';
          state.dfRoleFilter = rf;
          renderDataFlowPanel();
        } else if (act === 'df-peer' || act === 'df-pick') {
          const nextField = String(btn.dataset?.field || btn.getAttribute?.('data-field') || '').trim().toUpperCase();
          if (nextField) {
            if (act === 'df-peer' && state.dfField && state.dfField !== nextField) {
              state.dfTrail.push(state.dfField);
            }
            loadAndRenderDataFlow(nextField);
          }
        } else if (act === 'df-jump') {
          const lineNo = Number(btn.dataset?.line || btn.getAttribute?.('data-line')) || 1;
          if (state.dfPath && typeof window.ZL_OPEN_CODE === 'function') {
            window.ZL_OPEN_CODE(state.dfPath, { line: lineNo });
          }
          if (typeof window !== 'undefined' && Number(window.innerWidth) > 0 && window.innerWidth <= 768) {
            closeDataFlow(false);
          }
        } else if (act === 'df-def-jump') {
          const p = normalizePath(btn.dataset?.path || btn.getAttribute?.('data-path') || state.dfPath);
          const lineNo = Number(btn.dataset?.line || btn.getAttribute?.('data-line')) || 1;
          if (p && p !== state.dfPath && typeof window.ZL_CODE_VIEWER?.openSplit === 'function') {
            window.ZL_CODE_VIEWER.openSplit(p, { line: lineNo });
          } else if (p && typeof window.ZL_OPEN_CODE === 'function') {
            window.ZL_OPEN_CODE(p, { line: lineNo });
          }
          if (typeof window !== 'undefined' && Number(window.innerWidth) > 0 && window.innerWidth <= 768) {
            closeDataFlow(false);
          }
        } else if (act === 'df-boundary') {
          const idx = Number(btn.dataset?.bidx ?? btn.getAttribute?.('data-bidx'));
          const b = state.dfData?.boundaries?.[idx];
          if (!b) return;
          handleBoundaryClick(b);
        }
      });

      elDfModal.addEventListener('keydown', (e) => {
        if (state.dfOpen) e.stopPropagation?.();
      });
    }

    // 4. Field Change Impact Modal
    elFiModal = document.getElementById('zl-field-impact-modal');
    if (!elFiModal) {
      elFiModal = document.createElement('div');
      elFiModal.id = 'zl-field-impact-modal';
      elFiModal.setAttribute('role', 'dialog');
      elFiModal.setAttribute('aria-modal', 'true');
      elFiModal.setAttribute('aria-labelledby', 'zl-fi-title');
      elFiModal.hidden = true;
      elFiModal.innerHTML = (
        '<div class="zl-intel-dialog zl-fi-dialog">'
        + '<div class="zl-intel-hdr">'
        + '<div class="zl-intel-title-wrap">'
        + '<div class="zl-intel-title-row">'
        + '<h2 class="zl-intel-title" id="zl-fi-title">Field Change Impact</h2>'
        + '<span class="zl-intel-file-badge" data-role="fi-badge"></span>'
        + '</div>'
        + '<div class="zl-intel-sub" data-role="fi-sub"></div>'
        + '</div>'
        + '<div class="zl-intel-controls">'
        + '<button type="button" class="zl-intel-btn zl-intel-close" data-act="fi-close" aria-label="Close field change impact">×</button>'
        + '</div>'
        + '</div>'
        + '<div class="zl-fi-bar">'
        + '<div class="zl-fi-field-group zl-fi-fg-field">'
        + '<label class="zl-fi-lbl" for="zl-fi-field-input">Field</label>'
        + '<input id="zl-fi-field-input" type="text" class="zl-intel-input zl-fi-field-input" data-role="fi-field-input" placeholder="e.g. WS-CUST-AMT">'
        + '</div>'
        + '<div class="zl-fi-field-group zl-fi-fg-pic">'
        + '<label class="zl-fi-lbl" for="zl-fi-newpic-input">New size (PIC)</label>'
        + '<input id="zl-fi-newpic-input" type="text" class="zl-intel-input zl-fi-newpic-input" data-role="fi-newpic-input" placeholder="e.g. 9(9)V99">'
        + '</div>'
        + '<div class="zl-fi-field-group zl-fi-fg-copy">'
        + '<label class="zl-fi-lbl" for="zl-fi-copybook-input">Copybook (optional)</label>'
        + '<input id="zl-fi-copybook-input" type="text" class="zl-intel-input zl-fi-copy-input" data-role="fi-copybook-input" placeholder="e.g. CUSTCOPY.cpy">'
        + '</div>'
        + '<button type="button" class="zl-intel-btn is-primary zl-fi-submit-btn" data-act="fi-submit">Check Impact</button>'
        + '</div>'
        + '<div class="zl-df-scroll zl-fi-scroll" data-role="fi-scroll"></div>'
        + '</div>'
      );
      document.body.appendChild(elFiModal);

      elFiDialog = elFiModal.querySelector('.zl-fi-dialog');
      elFiBadge = elFiModal.querySelector('[data-role="fi-badge"]');
      elFiSub = elFiModal.querySelector('[data-role="fi-sub"]');
      elFiFieldInput = elFiModal.querySelector('[data-role="fi-field-input"]');
      elFiNewPicInput = elFiModal.querySelector('[data-role="fi-newpic-input"]');
      elFiCopyInput = elFiModal.querySelector('[data-role="fi-copybook-input"]');
      elFiScroll = elFiModal.querySelector('[data-role="fi-scroll"]');
      elFiClose = elFiModal.querySelector('[data-act="fi-close"]');

      const triggerImpactSubmit = () => {
        const fld = String(elFiFieldInput?.value || '').trim().toUpperCase();
        const pic = String(elFiNewPicInput?.value || '').trim();
        const cpy = String(elFiCopyInput?.value || '').trim();
        loadAndRenderFieldImpact(fld, { newPic: pic, copybook: cpy });
      };

      [elFiFieldInput, elFiNewPicInput, elFiCopyInput].forEach((inp) => {
        if (!inp) return;
        inp.addEventListener('keydown', (e) => {
          if (e && e.key === 'Enter') {
            e.preventDefault?.();
            triggerImpactSubmit();
          }
        });
      });

      elFiModal.addEventListener('click', (e) => {
        if (e.target === elFiModal) {
          closeFieldImpact(true);
          return;
        }
        const btn = e.target && typeof e.target.closest === 'function' ? e.target.closest('button[data-act]') : null;
        if (!btn) return;
        const act = btn.dataset?.act || btn.getAttribute?.('data-act');
        if (act === 'fi-close') {
          closeFieldImpact(true);
        } else if (act === 'fi-submit') {
          triggerImpactSubmit();
        } else if (act === 'fi-jump') {
          const targetPath = normalizePath(btn.dataset?.path || btn.getAttribute?.('data-path') || '');
          const lineNo = Number(btn.dataset?.line || btn.getAttribute?.('data-line')) || 1;
          if (targetPath && typeof window.ZL_OPEN_CODE === 'function') {
            window.ZL_OPEN_CODE(targetPath, { line: lineNo, context: `Field Impact · ${state.fiField}` });
          }
          if (typeof window !== 'undefined' && Number(window.innerWidth) > 0 && window.innerWidth <= 768) {
            closeFieldImpact(false);
          }
        }
      });

      elFiModal.addEventListener('keydown', (e) => {
        if (state.fiOpen) e.stopPropagation?.();
      });
    }

    bindCodeDrawerListeners();
    return true;
  }

  function handleBoundaryClick(b) {
    const kind = String(b.kind || '').toLowerCase();
    const rightPath = normalizePath(b.path || findFilePathByName(b.target));
    if (kind === 'call' && rightPath && typeof window.ZL_OPEN_CONTRACT === 'function') {
      closeDataFlow(false);
      window.ZL_OPEN_CONTRACT({
        kind: 'call',
        leftPath: state.dfPath,
        rightPath,
        target: b.target,
        leftLine: b.line || 1,
      });
      return;
    }
    if (kind === 'copybook' && rightPath) {
      if (typeof window.ZL_OPEN_CONTRACT === 'function') {
        closeDataFlow(false);
        window.ZL_OPEN_CONTRACT({
          kind: 'copy',
          leftPath: state.dfPath,
          rightPath,
          target: b.target,
          rightLine: b.line || 1,
        });
        return;
      }
      if (typeof window.ZL_CODE_VIEWER?.openSplit === 'function') {
        window.ZL_CODE_VIEWER.openSplit(rightPath, { line: b.line || 1 });
        return;
      }
    }
    const targetPath = rightPath || state.dfPath;
    if (targetPath && typeof window.ZL_OPEN_CODE === 'function') {
      window.ZL_OPEN_CODE(targetPath, { line: b.line || 1 });
    }
  }

  // ---------- Open / Close / Focus Trap ----------
  function capturePrevFocus(triggerEl) {
    if (!state.paraOpen && !state.dfOpen && !state.fiOpen) {
      state.prevFocus = triggerEl || (typeof document !== 'undefined' ? document.activeElement : null);
    }
  }

  function restorePrevFocus(shouldRestore) {
    const prev = state.prevFocus;
    state.prevFocus = null;
    if (shouldRestore && prev && typeof prev.focus === 'function' && prev.isConnected !== false) {
      try { prev.focus(); } catch { /* ignore focus errors */ }
    }
  }

  function openParaTree(opts = {}) {
    if (!ensureDom()) return null;
    const o = opts && typeof opts === 'object' ? opts : {};
    hideTooltip();
    if (state.dfOpen) closeDataFlow(false);
    if (state.fiOpen) closeFieldImpact(false);
    capturePrevFocus(o.triggerEl);

    const vs = getViewerState();
    state.paraPath = normalizePath(o.path || vs?.path || '');
    state.paraName = String(o.name || vs?.name || baseName(state.paraPath) || '');
    const paragraphs = Array.isArray(o.paragraphs) ? o.paragraphs : (vs?.analysis?.paragraphs || []);
    state.paraTree = buildParagraphCallTree(paragraphs);
    state.paraFilter = '';
    state.paraCollapsed = new Set();
    if (elPtFilter) elPtFilter.value = '';

    state.paraOpen = true;
    syncIntelScrollLock();
    animateShowEl(elPtModal, 'para', () => state.paraOpen);
    renderParaTreeModal();
    try {
      if (elPtFilter) elPtFilter.focus();
      else if (elPtClose) elPtClose.focus();
    } catch { /* ignore focus errors */ }
    return state.paraTree;
  }

  function closeParaTree(restoreFocus = true) {
    if (!state.paraOpen) return;
    state.paraOpen = false;
    syncIntelScrollLock();
    if (elPtModal) animateHideEl(elPtModal, 'para', () => state.paraOpen, 190);
    restorePrevFocus(restoreFocus);
  }

  function openDataFlow(field, opts = {}) {
    if (!ensureDom()) return Promise.resolve(null);
    const o = opts && typeof opts === 'object' ? opts : {};
    hideTooltip();
    if (state.paraOpen) closeParaTree(false);
    if (state.fiOpen) closeFieldImpact(false);
    capturePrevFocus(o.triggerEl);

    const vs = getViewerState();
    const targetPath = normalizePath(o.path || vs?.path || '');
    if (targetPath !== state.dfPath || !o.keepTrail) {
      state.dfTrail = [];
    }
    state.dfPath = targetPath;
    state.dfName = String(o.name || vs?.name || baseName(targetPath) || '');
    state.dfHighlightsOn = true;
    state.dfOpen = true;
    syncIntelScrollLock();
    animateShowEl(elDfModal, 'df', () => state.dfOpen);

    try {
      if (elDfInput) elDfInput.focus();
      else if (elDfClose) elDfClose.focus();
    } catch { /* ignore focus errors */ }

    return loadAndRenderDataFlow(field || '', o);
  }

  function closeDataFlow(restoreFocus = true) {
    if (!state.dfOpen) return;
    state.dfOpen = false;
    state.dfFetchSeq += 1;
    syncIntelScrollLock();
    if (elDfModal) animateHideEl(elDfModal, 'df', () => state.dfOpen, 210);
    setViewerFlowHighlights([]);
    restorePrevFocus(restoreFocus);
  }

  function openFieldImpact(field, opts = {}) {
    if (!isFieldImpactAvailable()) return Promise.resolve(null);
    if (!ensureDom()) return Promise.resolve(null);
    const o = opts && typeof opts === 'object' ? opts : {};
    hideTooltip();
    if (state.paraOpen) closeParaTree(false);
    if (state.dfOpen) closeDataFlow(false);
    capturePrevFocus(o.triggerEl);

    state.fiOpen = true;
    syncIntelScrollLock();
    animateShowEl(elFiModal, 'fi', () => state.fiOpen);
    try {
      if (elFiNewPicInput && field) elFiNewPicInput.focus();
      else if (elFiFieldInput) elFiFieldInput.focus();
      else if (elFiClose) elFiClose.focus();
    } catch { /* ignore focus errors */ }

    return loadAndRenderFieldImpact(field || '', {
      newPic: o.newPic !== undefined ? o.newPic : '',
      copybook: o.copybook !== undefined ? o.copybook : '',
    });
  }

  function closeFieldImpact(restoreFocus = true) {
    if (!state.fiOpen) return;
    state.fiOpen = false;
    state.fiFetchSeq += 1;
    syncIntelScrollLock();
    if (elFiModal) animateHideEl(elFiModal, 'fi', () => state.fiOpen, 190);
    restorePrevFocus(restoreFocus);
  }

  function close(restoreFocus = true) {
    hideTooltip();
    if (state.fiOpen) closeFieldImpact(restoreFocus);
    if (state.dfOpen) closeDataFlow(restoreFocus);
    if (state.paraOpen) closeParaTree(restoreFocus);
  }

  function isOpen() {
    return Boolean(state.paraOpen || state.dfOpen || state.fiOpen);
  }

  function getFocusableControls(dialogEl) {
    if (!dialogEl || typeof dialogEl.querySelectorAll !== 'function') return [];
    const nodes = dialogEl.querySelectorAll(
      'button:not([disabled]), select:not([disabled]), input:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])',
    );
    return [...nodes].filter((el) => {
      if (el.hidden || el.disabled) return false;
      if (typeof el.closest === 'function' && el.closest('[hidden]')) return false;
      let cur = el.parentNode;
      while (cur && cur !== dialogEl) {
        if (cur.hidden) return false;
        cur = cur.parentNode;
      }
      return true;
    });
  }

  function handleKeydown(e) {
    if (!e) return false;
    if (handledEvents.has(e)) return true;

    const key = e.key;
    if (key === 'Escape') {
      if (state.fiOpen) {
        e.preventDefault?.();
        e.stopImmediatePropagation?.();
        handledEvents.add(e);
        closeFieldImpact(true);
        return true;
      }
      if (state.dfOpen) {
        e.preventDefault?.();
        e.stopImmediatePropagation?.();
        handledEvents.add(e);
        closeDataFlow(true);
        return true;
      }
      if (state.paraOpen) {
        e.preventDefault?.();
        e.stopImmediatePropagation?.();
        handledEvents.add(e);
        closeParaTree(true);
        return true;
      }
      if (state.tipOpen) {
        e.preventDefault?.();
        e.stopImmediatePropagation?.();
        handledEvents.add(e);
        hideTooltip();
        return true;
      }
      return false;
    }

    if (key === 'Tab' && (state.fiOpen || state.dfOpen || state.paraOpen)) {
      const dialogEl = state.fiOpen ? elFiDialog : (state.dfOpen ? elDfDialog : elPtDialog);
      const focusables = getFocusableControls(dialogEl);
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

    if (state.fiOpen || state.dfOpen || state.paraOpen) {
      const modalEl = state.fiOpen ? elFiModal : (state.dfOpen ? elDfModal : elPtModal);
      const active = typeof document !== 'undefined' ? document.activeElement : null;
      const target = e.target || null;
      const insideModal = Boolean(
        modalEl && (
          (active && typeof modalEl.contains === 'function' && modalEl.contains(active))
          || (target && typeof modalEl.contains === 'function' && modalEl.contains(target))
        ),
      );
      const mod = Boolean(e.ctrlKey || e.metaKey);
      if (insideModal && !mod && !e.altKey) {
        const k = String(key || '');
        const isSingleOrNavKey = k.length === 1
          || k === 'Backspace' || k === 'ArrowLeft' || k === 'ArrowRight';
        if (isSingleOrNavKey) {
          handledEvents.add(e);
          return true;
        }
      }
    }

    return false;
  }

  // ---------- Global Events ----------
  function handleCodeLoaded(ev) {
    bindCodeDrawerListeners();
    hideTooltip();
    const detail = ev && ev.detail ? ev.detail : {};
    const vm = getViewerMeta();
    const loadedPath = normalizePath(detail.path || vm?.path || '');
    const lang = String(detail.language || vm?.language || '');
    if (state.dfOpen && loadedPath && state.dfPath && loadedPath !== state.dfPath) {
      closeDataFlow(false);
    }
    if (loadedPath && isCobolLanguage(lang, loadedPath)) {
      if (getServer()?.sourceSymbols === true) {
        loadSymbolsForPath(loadedPath);
      } else {
        const vs = getViewerState();
        if (vs && vs.path === loadedPath && vs.lines.length) {
          getCachedSymbolsSync(loadedPath, vs.lines, vs.startLine);
        }
      }
    }
  }

  function handleRefresh(ev) {
    const st = ev && ev.detail && ev.detail.state;
    if (st && st !== 'idle') return;
    clearCache();
    hideTooltip();
    if (state.dfOpen && state.dfField) {
      loadAndRenderDataFlow(state.dfField, { path: state.dfPath, keepTrail: true });
    }
    if (state.fiOpen && state.fiField) {
      loadAndRenderFieldImpact(state.fiField, { newPic: state.fiNewPic, copybook: state.fiCopybook });
    }
    if (state.paraOpen) {
      const vs = getViewerState();
      if (vs && vs.analysis?.paragraphs) {
        state.paraTree = buildParagraphCallTree(vs.analysis.paragraphs);
        renderParaTreeModal();
      }
    }
  }

  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('keydown', (e) => {
      handleKeydown(e);
    }, true);
    window.addEventListener('zl-code-loaded', handleCodeLoaded);
    window.addEventListener('zl-refresh', handleRefresh);
  }

  // Eager mount if body exists
  ensureDom();

  // ---------- Public Global API ----------
  if (typeof window !== 'undefined') {
    window.ZL_OPEN_PARA_TREE = (opts) => openParaTree(opts || {});
    window.ZL_OPEN_DATAFLOW = (field, opts) => openDataFlow(field, opts || {});
    window.ZL_OPEN_FIELD_IMPACT = (field, opts) => openFieldImpact(field, opts || {});
    window.ZL_COBOL_INTEL = Object.freeze({
      openParaTree,
      openDataFlow,
      openFieldImpact,
      close,
      isOpen,
      handleKeydown,
      clearCache,
      lookupSymbol,
      _internal: Object.freeze({
        extractClientSymbols,
        buildParagraphCallTree,
        filterParaNodes,
        analyzeClientDataFlow,
        renderTooltipHtml,
        extractTokenAtOffset,
        loadSymbolsForPath,
        fetchDataFlow,
        fetchFieldImpact,
        isFieldImpactAvailable,
        showTooltipForSymbol,
        hideTooltip,
        bindCodeDrawerListeners,
        getState: () => ({
          tipOpen: state.tipOpen,
          tipSymbol: state.tipSymbol ? state.tipSymbol.name : '',
          paraOpen: state.paraOpen,
          paraPath: state.paraPath,
          dfOpen: state.dfOpen,
          dfPath: state.dfPath,
          dfField: state.dfField,
          dfRoleFilter: state.dfRoleFilter,
          dfHighlightsOn: state.dfHighlightsOn,
          dfTrail: [...state.dfTrail],
          fiOpen: state.fiOpen,
          fiField: state.fiField,
          fiNewPic: state.fiNewPic,
          symbolCacheSize: state.symbolCache.size,
          dataflowCacheSize: state.dataflowCache.size,
        }),
      }),
    });
  }
})();
