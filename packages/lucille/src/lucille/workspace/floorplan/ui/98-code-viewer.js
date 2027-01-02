// lucille: Integrated Floorplan Code Viewer drawer (right-docked / bottom split / fullscreen).
// Talks to live server via GET /api/source when window.FLOORPLAN_SERVER?.source === true,
// and falls back gracefully to embedded static excerpts or metadata summaries offline.
// Exposes window.ZL_OPEN_CODE(path, opts) and window.ZL_CODE_VIEWER.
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
  const isLiveSource = () => Boolean(window.FLOORPLAN_SERVER && window.FLOORPLAN_SERVER.source === true);
  const isSourceGitEnabled = () => Boolean(window.FLOORPLAN_SERVER && window.FLOORPLAN_SERVER.sourceGit === true);
  const isSourceContractEnabled = () => Boolean(window.FLOORPLAN_SERVER && window.FLOORPLAN_SERVER.sourceContract === true);

  // ---------- Pure Helpers (paths, language detection, syntax highlighting, cross-refs) ----------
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
    return 'TEXT';
  }

  const COBOL_KW = new Set([
    'ACCEPT', 'ACCESS', 'ADD', 'ADVANCING', 'AFTER', 'ALL', 'ALPHABET', 'ALPHABETIC', 'ALPHANUMERIC',
    'ALTER', 'ALTERNATE', 'AND', 'ANY', 'ARE', 'AREA', 'AREAS', 'ASCENDING', 'ASSIGN', 'AT', 'AUTHOR',
    'BEFORE', 'BINARY', 'BLANK', 'BLOCK', 'BOTTOM', 'BY', 'CALL', 'CANCEL', 'CHARACTER', 'CHARACTERS',
    'CICS', 'CLASS', 'CLOSE', 'CODE-SET', 'COLLATING', 'COMMA', 'COMMAREA', 'COMMIT', 'COMP', 'COMP-1',
    'COMP-2', 'COMP-3', 'COMP-4', 'COMP-5', 'COMPUTATIONAL', 'COMPUTATIONAL-3', 'COMPUTE', 'CONFIGURATION',
    'CONTAINS', 'CONTENT', 'CONTINUE', 'CONVERTING', 'COPY', 'CORR', 'CORRESPONDING', 'COUNT', 'CURRENCY',
    'CURSOR', 'DATA', 'DATE', 'DAY', 'DEBUGGING', 'DECIMAL-POINT', 'DECLARATIVES', 'DECLARE', 'DELETE',
    'DELIMITED', 'DELIMITER', 'DEPENDING', 'DESCENDING', 'DISPLAY', 'DIVIDE', 'DIVISION', 'DLI', 'DOWN',
    'DUPLICATES', 'DYNAMIC', 'EIBRESP', 'ELSE', 'END', 'END-ADD', 'END-CALL', 'END-COMPUTE', 'END-DELETE',
    'END-DIVIDE', 'END-EVALUATE', 'END-EXEC', 'END-IF', 'END-MULTIPLY', 'END-OF-PAGE', 'END-PERFORM',
    'END-READ', 'END-RETURN', 'END-REWRITE', 'END-SEARCH', 'END-START', 'END-STRING', 'END-SUBTRACT',
    'END-UNSTRING', 'END-WRITE', 'ENTRY', 'ENVIRONMENT', 'EOP', 'EQUAL', 'ERROR', 'EVALUATE', 'EVERY',
    'EXCEPTION', 'EXEC', 'EXIT', 'EXTEND', 'EXTERNAL', 'FALSE', 'FD', 'FETCH', 'FILE', 'FILE-CONTROL',
    'FILLER', 'FINAL', 'FIRST', 'FOOTING', 'FOR', 'FROM', 'FUNCTION', 'GIVING', 'GLOBAL', 'GO', 'GOBACK',
    'GREATER', 'HANDLE', 'HIGH-VALUE', 'HIGH-VALUES', 'I-O', 'I-O-CONTROL', 'IDENTIFICATION', 'IF', 'IN',
    'INDEX', 'INDEXED', 'INDICATE', 'INITIAL', 'INITIALIZE', 'INPUT', 'INPUT-OUTPUT', 'INSERT', 'INSPECT',
    'INSTALLATION', 'INTO', 'INVALID', 'IS', 'JUST', 'JUSTIFIED', 'KEY', 'LABEL', 'LEADING', 'LEFT',
    'LENGTH', 'LESS', 'LIMIT', 'LINAGE', 'LINE', 'LINES', 'LINK', 'LINKAGE', 'LOCAL-STORAGE', 'LOCK',
    'LOW-VALUE', 'LOW-VALUES', 'MAP', 'MAPSET', 'MEMORY', 'MERGE', 'MODE', 'MOVE', 'MULTIPLE', 'MULTIPLY',
    'NATIVE', 'NEGATIVE', 'NEXT', 'NO', 'NOT', 'NULL', 'NULLS', 'NUMERIC', 'OBJECT-COMPUTER', 'OCCURS',
    'OF', 'OFF', 'OMITTED', 'ON', 'OPEN', 'OPTIONAL', 'OR', 'ORDER', 'ORGANIZATION', 'OTHER', 'OUTPUT',
    'OVERFLOW', 'PACKED-DECIMAL', 'PADDING', 'PAGE', 'PERFORM', 'PIC', 'PICTURE', 'POINTER', 'POSITION',
    'POSITIVE', 'PROCEDURE', 'PROCEDURES', 'PROCEED', 'PROGRAM', 'PROGRAM-ID', 'QUOTE', 'QUOTES', 'RANDOM',
    'READ', 'RECEIVE', 'RECORD', 'RECORDS', 'REDEFINES', 'REEL', 'REFERENCE', 'RELATIVE', 'RELEASE',
    'REMAINDER', 'REMOVAL', 'RENAMES', 'REPLACE', 'REPLACING', 'REPORT', 'RESERVE', 'RESP', 'RETURN',
    'RETURNING', 'REVERSED', 'REWIND', 'REWRITE', 'RIGHT', 'ROLLBACK', 'ROUNDED', 'RUN', 'SAME', 'SD',
    'SEARCH', 'SECTION', 'SECURITY', 'SELECT', 'SEND', 'SENTENCE', 'SEPARATE', 'SEQUENCE', 'SEQUENTIAL',
    'SET', 'SIGN', 'SIZE', 'SORT', 'SOURCE-COMPUTER', 'SPACE', 'SPACES', 'SPECIAL-NAMES', 'SQL', 'SQLCA',
    'SQLCODE', 'STANDARD', 'STANDARD-1', 'STANDARD-2', 'START', 'STATUS', 'STOP', 'STRING', 'SUBTRACT',
    'SUPPRESS', 'SYMBOLIC', 'SYNC', 'SYNCHRONIZED', 'SYNCPOINT', 'TALLYING', 'TAPE', 'TEST', 'THAN',
    'THEN', 'THROUGH', 'THRU', 'TIME', 'TIMES', 'TO', 'TOP', 'TRAILING', 'TRANSID', 'TRUE', 'TYPE', 'UNIT',
    'UNSTRING', 'UNTIL', 'UP', 'UPDATE', 'UPON', 'USAGE', 'USE', 'USING', 'VALUE', 'VALUES', 'VARYING',
    'WHEN', 'WHERE', 'WITH', 'WORDS', 'WORKING-STORAGE', 'WRITE', 'XCTL', 'ZERO', 'ZEROES', 'ZEROS',
  ]);

  const JCL_OPS = new Set([
    'JOB', 'EXEC', 'DD', 'PROC', 'PEND', 'SET', 'IF', 'THEN', 'ELSE', 'ENDIF', 'INCLUDE',
    'JCLLIB', 'OUTPUT', 'CNTL', 'ENDCNTL', 'COMMAND', 'XMIT', 'SCHEDULE', 'EXPORT', 'NOTIFY',
  ]);

  const JCL_PARAMS = new Set([
    'PGM', 'PROC', 'DSN', 'DSNAME', 'DISP', 'SPACE', 'DCB', 'UNIT', 'VOL', 'VOLUME', 'SYSOUT',
    'CLASS', 'MSGCLASS', 'MSGLEVEL', 'REGION', 'COND', 'PARM', 'PARMDD', 'MEMBER', 'ORDER', 'TIME',
    'NOTIFY', 'TYPRUN', 'USER', 'GROUP', 'DUMMY', 'DATA', 'DLM', 'RECFM', 'LRECL', 'BLKSIZE',
    'DSORG', 'AMP', 'DATACLAS', 'STORCLAS', 'MGMTCLAS', 'LIKE', 'REFDD', 'AVGREC', 'FREE', 'HOLD',
  ]);

  const PLI_KW = new Set([
    'ACTIVATE', 'ALLOCATE', 'AUTO', 'AUTOMATIC', 'BASED', 'BEGIN', 'BIN', 'BINARY', 'BIT', 'BUILTIN',
    'BY', 'CALL', 'CHAR', 'CHARACTER', 'CHECK', 'CICS', 'CLOSE', 'CONDITION', 'CONTROLLED', 'CTL',
    'DCL', 'DEC', 'DECIMAL', 'DECLARE', 'DEFAULT', 'DEFINED', 'DELETE', 'DLI', 'DO', 'EDIT', 'ELSE',
    'END', 'ENTRY', 'ENV', 'ENVIRONMENT', 'EXEC', 'EXIT', 'EXT', 'EXTERNAL', 'FETCH', 'FILE', 'FIXED',
    'FLOAT', 'FORMAT', 'FREE', 'FROM', 'GET', 'GO', 'GOTO', 'GRAPHIC', 'IF', 'INCLUDE', 'INIT', 'INITIAL',
    'INPUT', 'INT', 'INTERNAL', 'INTO', 'KEY', 'KEYED', 'LEAVE', 'LIKE', 'LIST', 'LOCATE', 'MAIN', 'NONE',
    'ON', 'OPEN', 'OPTIONS', 'OTHER', 'OTHERWISE', 'OUTPUT', 'PACKAGE', 'PIC', 'PICTURE', 'POINTER',
    'PRINT', 'PROC', 'PROCEDURE', 'PTR', 'PUT', 'READ', 'RECORD', 'RECURSIVE', 'REENTRANT', 'RELEASE',
    'REPEAT', 'RETURN', 'RETURNS', 'REVERT', 'REWRITE', 'SELECT', 'SEQUENTIAL', 'SIGNAL', 'SKIP', 'SQL',
    'STATIC', 'STOP', 'STREAM', 'THEN', 'TITLE', 'TO', 'UNALIGNED', 'UNTIL', 'UPDATE', 'VARYING', 'WHEN',
    'WHILE', 'WRITE',
  ]);

  const HLASM_OPS = new Set([
    'A', 'ABEND', 'AGO', 'AH', 'AIF', 'AL', 'ALR', 'AMODE', 'ANOP', 'AP', 'AR', 'B', 'BAL', 'BALR',
    'BAS', 'BASR', 'BC', 'BCR', 'BCT', 'BCTR', 'BE', 'BH', 'BL', 'BNE', 'BNH', 'BNL', 'BNZ', 'BR',
    'BXH', 'BXLE', 'BZ', 'C', 'CALL', 'CH', 'CL', 'CLC', 'CLCL', 'CLI', 'CLM', 'CLOSE', 'CLR', 'COPY',
    'CP', 'CR', 'CSECT', 'CVB', 'CVD', 'D', 'DC', 'DELETE', 'DFHEIENT', 'DFHEIRET', 'DP', 'DR', 'DROP',
    'DS', 'DSECT', 'ED', 'EDMK', 'EJECT', 'END', 'ENTRY', 'EQU', 'EX', 'EXEC', 'EXTRN', 'FREEMAIN',
    'GBLA', 'GBLB', 'GBLC', 'GET', 'GETMAIN', 'IC', 'ICM', 'L', 'LA', 'LCLA', 'LCLB', 'LCLC', 'LH',
    'LINK', 'LM', 'LOAD', 'LR', 'LTORG', 'LTR', 'M', 'MACRO', 'MEND', 'MEXIT', 'MH', 'MNOTE', 'MP',
    'MR', 'MVC', 'MVCL', 'MVI', 'MVN', 'MVO', 'MVZ', 'N', 'NC', 'NI', 'NOP', 'NOPR', 'NR', 'O', 'OC',
    'OI', 'OPEN', 'OR', 'ORG', 'PACK', 'POP', 'PRINT', 'PUSH', 'PUT', 'READ', 'RETURN', 'RMODE', 'RSECT',
    'S', 'SAVE', 'SETA', 'SETB', 'SETC', 'SH', 'SL', 'SLA', 'SLDA', 'SLDL', 'SLL', 'SLR', 'SP', 'SPACE',
    'SR', 'SRA', 'SRDA', 'SRDL', 'SRL', 'ST', 'START', 'STC', 'STCM', 'STH', 'STM', 'STORAGE', 'SVC',
    'TITLE', 'TM', 'TR', 'TRT', 'UNPK', 'USING', 'WRITE', 'WTO', 'WXTRN', 'X', 'XC', 'XCTL', 'XI', 'XR',
    'ZAP',
  ]);

  const SQL_KW = new Set([
    'ADD', 'ALIAS', 'ALL', 'ALTER', 'AND', 'AS', 'ASC', 'AUDIT', 'BETWEEN', 'BUFFERPOOL', 'BY', 'CASE',
    'CCSID', 'CHECK', 'CLOSE', 'COLUMN', 'COMMIT', 'CONSTRAINT', 'CREATE', 'CURRENT', 'CURSOR', 'DATABASE',
    'DECLARE', 'DEFAULT', 'DELETE', 'DESC', 'DISTINCT', 'DROP', 'ELSE', 'END', 'EXISTS', 'FETCH', 'FOR',
    'FOREIGN', 'FROM', 'FUNCTION', 'GRANT', 'GROUP', 'HAVING', 'IN', 'INDEX', 'INNER', 'INSERT', 'INTO',
    'IS', 'JOIN', 'KEY', 'LEFT', 'LIKE', 'NOT', 'NULL', 'ON', 'OPEN', 'OR', 'ORDER', 'OUTER', 'PARTITION',
    'PRIMARY', 'PROCEDURE', 'REFERENCES', 'REVOKE', 'RIGHT', 'ROLLBACK', 'SCHEMA', 'SELECT', 'SET',
    'STOGROUP', 'SYNONYM', 'TABLE', 'TABLESPACE', 'THEN', 'TRIGGER', 'UNION', 'UNIQUE', 'UPDATE', 'VALUES',
    'VIEW', 'WHEN', 'WHERE', 'WITH',
  ]);

  const SQL_TYPES = new Set([
    'BIGINT', 'BINARY', 'BLOB', 'CHAR', 'CHARACTER', 'CLOB', 'DATE', 'DEC', 'DECIMAL', 'DOUBLE', 'FLOAT',
    'GRAPHIC', 'INT', 'INTEGER', 'LONG', 'NUMERIC', 'REAL', 'ROWID', 'SMALLINT', 'TIME', 'TIMESTAMP',
    'VARBINARY', 'VARCHAR', 'VARGRAPHIC', 'XML',
  ]);

  const BMS_MACROS = new Set([
    'AREA', 'DATASET', 'DBD', 'DBDGEN', 'DFHMDF', 'DFHMDI', 'DFHMSD', 'DFLD', 'DIV', 'DPAGE', 'END',
    'FIELD', 'FINISH', 'FMT', 'FMTEND', 'LCHILD', 'LPAGE', 'MFLD', 'MSG', 'MSGEND', 'PCB', 'PRINT',
    'PSBGEN', 'SEG', 'SEGM', 'SENFLD', 'SENSEG', 'XDFLD',
  ]);

  const CSD_VERBS = new Set([
    'ADD', 'ALTER', 'APPEND', 'COPY', 'DEFINE', 'DELETE', 'LIST', 'LOCK', 'UNLOCK',
  ]);

  const CSD_RES = new Set([
    'CONNECTION', 'DB2CONN', 'DB2ENTRY', 'DB2TRAN', 'FILE', 'GROUP', 'LIBRARY', 'LIST', 'MAPSET',
    'PIPELINE', 'PROFILE', 'PROGRAM', 'SESSIONS', 'TCPIPSERVICE', 'TDQUEUE', 'TERMINAL', 'TRANSACTION',
    'TSMODEL', 'TYPETERM', 'URIMAP', 'WEBSERVICE',
  ]);

  const REXX_KW = new Set([
    'ADDRESS', 'ARG', 'BY', 'CALL', 'DO', 'DROP', 'ELSE', 'END', 'EXIT', 'EXPOSE', 'FOR', 'FOREVER',
    'IF', 'INTERPRET', 'ITERATE', 'LEAVE', 'NOP', 'NUMERIC', 'OPTIONS', 'OTHERWISE', 'PARSE', 'PROCEDURE',
    'PULL', 'PUSH', 'QUEUE', 'RETURN', 'SAY', 'SELECT', 'SIGNAL', 'THEN', 'TO', 'TRACE', 'UNTIL', 'UPPER',
    'VALUE', 'VAR', 'WHEN', 'WHILE', 'WITH',
  ]);

  function tok(cls, text) {
    return `<span class="zl-tok-${cls}">${escHtml(text)}</span>`;
  }

  const FREE_COBOL_LEAD_RE = /^\s{0,5}(?:\*>|IDENTIFICATION\b|ID\s+DIVISION\b|ENVIRONMENT\b|DATA\b|PROCEDURE\b|PROGRAM-ID\b|WORKING-STORAGE\b|LINKAGE\b|LOCAL-STORAGE\b|FILE-CONTROL\b|FD\b|SD\b|01\b|05\b|10\b|77\b|88\b|COPY\b|EXEC\b|END-EXEC\b|MOVE\b|PERFORM\b|IF\b|ELSE\b|END-IF\b|EVALUATE\b|WHEN\b|END-EVALUATE\b|CALL\b|ACCEPT\b|RETURN\b|SEARCH\b|STRING\b|UNSTRING\b|DELETE\b|DIVIDE\b|MULTIPLY\b|ADD\b|SUBTRACT\b|COMPUTE\b|DISPLAY\b|OPEN\b|CLOSE\b|READ\b|WRITE\b|REWRITE\b|START\b|STOP\b|GOBACK\b|EXIT\b|SET\b|INITIALIZE\b|INSPECT\b|GO\b|CONTINUE\b)/i;
  const FREE_COBOL_LABEL_RE = /^\s{0,5}[A-Za-z][A-Za-z0-9-]*\s*(?:SECTION\s*)?\.\s*(?:\*>.*)?$/i;

  function isLikelyFixedCobol(line) {
    if (line.length < 7) return false;
    if (FREE_COBOL_LEAD_RE.test(line) || FREE_COBOL_LABEL_RE.test(line)) {
      return false;
    }
    const seq = line.slice(0, 6);
    const ind = line[6];
    // Reject col-1 hyphenated identifiers (e.g. UPDATE-ACCOUNT.) where index 6 is '-'
    if (/^[A-Za-z]{2,6}$/.test(seq) && (ind === '-' || ind === ' ' || ind === 'D' || ind === 'd')) {
      if (ind === '-' && /^[A-Za-z0-9]/.test(line.slice(7))) return false;
      if (ind === ' ' && COBOL_KW.has(seq.toUpperCase())) return false;
    }
    return /^[0-9A-Za-z ]{6}$/.test(seq) && (ind === ' ' || ind === '*' || ind === '/' || ind === '-' || ind === 'D' || ind === 'd');
  }

  function detectFixedCobolFile(lines) {
    if (!Array.isArray(lines) || !lines.length) return false;
    let sampled = 0;
    let freeVotes = 0;
    let fixedVotes = 0;
    let strongFixed = 0;
    for (let i = 0; i < lines.length && sampled < 100; i++) {
      const ln = String(lines[i] ?? '');
      if (!ln.trim()) continue;
      sampled += 1;
      if (/^\s*>>\s*SOURCE\s+(?:FORMAT\s+(?:IS\s+)?)?FREE\b/i.test(ln)) return false;
      if (/^\s*>>\s*SOURCE\s+(?:FORMAT\s+(?:IS\s+)?)?FIXED\b/i.test(ln)) return true;
      if (/^\d{6}[ */\-\Dd]/.test(ln)) {
        fixedVotes += 2;
        strongFixed += 1;
        continue;
      }
      if (/^ {6}[*/-]/.test(ln)) {
        fixedVotes += 2;
        strongFixed += 1;
        continue;
      }
      if (FREE_COBOL_LEAD_RE.test(ln) || FREE_COBOL_LABEL_RE.test(ln)) {
        freeVotes += 1;
        continue;
      }
      if (/^ {7,}\S/.test(ln)) {
        fixedVotes += 1;
        continue;
      }
      if (/^[0-9A-Za-z]{6}[*/]/.test(ln)) {
        fixedVotes += 1;
        strongFixed += 1;
      }
    }
    if (freeVotes > 0 && strongFixed === 0 && fixedVotes <= freeVotes * 2) return false;
    if (freeVotes >= 2 && freeVotes * 2 >= fixedVotes) return false;
    return fixedVotes > 0;
  }

  function highlightCobolCodeSegment(seg, isAreaAStart) {
    if (!seg) return '';
    // Division / section heading check
    const trimLead = seg.trimStart();
    if (/^(?:IDENTIFICATION|ID|ENVIRONMENT|DATA|PROCEDURE)\s+DIVISION\b/i.test(trimLead)
      || /^[A-Z0-9][A-Z0-9-]*\s+SECTION\s*\.?\s*$/i.test(trimLead)) {
      return tok('heading', seg);
    }
    // Paragraph label in Area A (starts in cols 8-11, single identifier ending with '.')
    if (isAreaAStart && /^\s{0,3}[A-Z0-9][A-Z0-9-]*\s*\.\s*$/i.test(seg) && !COBOL_KW.has(trimLead.replace(/\.\s*$/, '').toUpperCase())) {
      return tok('label', seg);
    }
    // Single-pass token scanner
    const re = /(\*>.*$)|('(?:''|[^'])*'|"(?:""|[^"])*")|(\bEXEC\s+(?:CICS|SQL|DLI)\b|\bEND-EXEC\b)|(\b(?:PIC|PICTURE)\s+(?:IS\s+)?[^\s.,;]+)|(\b[A-Za-z][A-Za-z0-9-]*\b)|(\b\d+(?:\.\d+)?\b)/gi;
    let out = '';
    let last = 0;
    let m;
    while ((m = re.exec(seg)) !== null) {
      if (m.index > last) out += escHtml(seg.slice(last, m.index));
      const full = m[0];
      if (m[1]) out += tok('comment', full);
      else if (m[2]) out += tok('string', full);
      else if (m[3]) out += tok('exec', full);
      else if (m[4]) {
        const parts = full.match(/^(\S+)(\s+.*)$/);
        if (parts) out += tok('keyword', parts[1]) + tok('type', parts[2]);
        else out += tok('type', full);
      } else if (m[5]) {
        const up = full.toUpperCase();
        if (COBOL_KW.has(up)) out += tok('keyword', full);
        else out += escHtml(full);
      } else if (m[6]) {
        out += tok('number', full);
      }
      last = re.lastIndex;
    }
    if (last < seg.length) out += escHtml(seg.slice(last));
    return out;
  }

  function highlightJclLine(line) {
    if (line.startsWith('//*')) return tok('comment', line);
    if (line === '/*' || line === '//') return tok('meta', line);
    if (!line.startsWith('//')) return escHtml(line);
    let out = tok('op', '//');
    let rest = line.slice(2);
    // Optional name field immediately after //
    const nm = rest.match(/^([A-Za-z$@#][A-Za-z0-9$@#.]*)/);
    if (nm) {
      out += tok('label', nm[1]);
      rest = rest.slice(nm[1].length);
    }
    const re = /('(?:''|[^'])*')|(&+[A-Za-z$@#][A-Za-z0-9$@#]*)|(\b[A-Za-z][A-Za-z0-9]*)(?==)|(\b[A-Za-z][A-Za-z0-9]*\b)/g;
    let last = 0;
    let m;
    let seenOp = false;
    while ((m = re.exec(rest)) !== null) {
      if (m.index > last) out += escHtml(rest.slice(last, m.index));
      const full = m[0];
      if (m[1]) out += tok('string', full);
      else if (m[2]) out += tok('var', full);
      else if (m[3]) {
        const up = full.toUpperCase();
        out += JCL_PARAMS.has(up) ? tok('type', full) : escHtml(full);
      } else if (m[4]) {
        const up = full.toUpperCase();
        if (!seenOp && JCL_OPS.has(up)) {
          seenOp = true;
          out += tok('keyword', full);
        } else if (JCL_PARAMS.has(up)) {
          out += tok('type', full);
        } else {
          out += escHtml(full);
        }
      }
      last = re.lastIndex;
    }
    if (last < rest.length) out += escHtml(rest.slice(last));
    return out;
  }

  function highlightPliLine(line) {
    const re = /(\/\*[\s\S]*?\*\/|\/\*.*$)|('(?:''|[^'])*'|"(?:""|[^"])*")|(%\s*[A-Za-z][A-Za-z0-9_]*)|(\bEXEC\s+(?:CICS|SQL|DLI)\b)|(\b[A-Za-z_$@#][A-Za-z0-9_$@#]*)(?=\s*:)|(\b[A-Za-z][A-Za-z0-9_]*\b)|(\b\d+(?:\.\d+)?\b)/gi;
    let out = '';
    let last = 0;
    let m;
    while ((m = re.exec(line)) !== null) {
      if (m.index > last) out += escHtml(line.slice(last, m.index));
      const full = m[0];
      if (m[1]) out += tok('comment', full);
      else if (m[2]) out += tok('string', full);
      else if (m[3] || m[4]) out += tok('exec', full);
      else if (m[5]) out += tok('label', full);
      else if (m[6]) out += PLI_KW.has(full.toUpperCase()) ? tok('keyword', full) : escHtml(full);
      else if (m[7]) out += tok('number', full);
      last = re.lastIndex;
    }
    if (last < line.length) out += escHtml(line.slice(last));
    return out;
  }

  function highlightHlasmLine(line) {
    if (line.startsWith('*') || line.startsWith('.*')) return tok('comment', line);
    let out = '';
    let rest = line;
    const lbl = rest.match(/^([A-Za-z$@#_.][A-Za-z0-9$@#_.]*)/);
    if (lbl) {
      out += tok('label', lbl[1]);
      rest = rest.slice(lbl[1].length);
    }
    const re = /([A-Za-z]'[^']*'|'(?:''|[^'])*')|(&[A-Za-z$@#][A-Za-z0-9$@#]*)|(\bR(?:1[0-5]|[0-9])\b)|(\b[A-Za-z][A-Za-z0-9]*\b)|(\b\d+\b)/g;
    let last = 0;
    let m;
    let seenOp = false;
    while ((m = re.exec(rest)) !== null) {
      if (m.index > last) out += escHtml(rest.slice(last, m.index));
      const full = m[0];
      if (m[1]) out += tok('string', full);
      else if (m[2]) out += tok('var', full);
      else if (m[3]) out += tok('type', full);
      else if (m[4]) {
        const up = full.toUpperCase();
        if (!seenOp && HLASM_OPS.has(up)) {
          seenOp = true;
          out += tok('keyword', full);
        } else {
          out += escHtml(full);
        }
      } else if (m[5]) out += tok('number', full);
      last = re.lastIndex;
    }
    if (last < rest.length) out += escHtml(rest.slice(last));
    return out;
  }

  function highlightSqlLine(line) {
    const re = /(--.*$|\/\*[\s\S]*?\*\/)|('(?:''|[^'])*')|(\b[A-Za-z][A-Za-z0-9_]*\b)|(\b\d+(?:\.\d+)?\b)/gi;
    let out = '';
    let last = 0;
    let m;
    while ((m = re.exec(line)) !== null) {
      if (m.index > last) out += escHtml(line.slice(last, m.index));
      const full = m[0];
      if (m[1]) out += tok('comment', full);
      else if (m[2]) out += tok('string', full);
      else if (m[3]) {
        const up = full.toUpperCase();
        if (SQL_KW.has(up)) out += tok('keyword', full);
        else if (SQL_TYPES.has(up)) out += tok('type', full);
        else out += escHtml(full);
      } else if (m[4]) out += tok('number', full);
      last = re.lastIndex;
    }
    if (last < line.length) out += escHtml(line.slice(last));
    return out;
  }

  function highlightBmsLine(line) {
    if (line.startsWith('*')) return tok('comment', line);
    let out = '';
    let rest = line;
    const lbl = rest.match(/^([A-Za-z$@#][A-Za-z0-9$@#]*)/);
    if (lbl) {
      out += tok('label', lbl[1]);
      rest = rest.slice(lbl[1].length);
    }
    const re = /('(?:''|[^'])*')|(\b[A-Za-z][A-Za-z0-9]*)(?==)|(\b[A-Za-z][A-Za-z0-9]*\b)|(\b\d+\b)/g;
    let last = 0;
    let m;
    while ((m = re.exec(rest)) !== null) {
      if (m.index > last) out += escHtml(rest.slice(last, m.index));
      const full = m[0];
      if (m[1]) out += tok('string', full);
      else if (m[2]) out += tok('type', full);
      else if (m[3]) out += BMS_MACROS.has(full.toUpperCase()) ? tok('exec', full) : escHtml(full);
      else if (m[4]) out += tok('number', full);
      last = re.lastIndex;
    }
    if (last < rest.length) out += escHtml(rest.slice(last));
    return out;
  }

  function highlightCsdLine(line) {
    if (/^\s*\*/.test(line)) return tok('comment', line);
    const re = /('(?:''|[^'])*')|(\b[A-Za-z][A-Za-z0-9]*)(?=\()|(\b[A-Za-z][A-Za-z0-9]*\b)|(\b\d+\b)/g;
    let out = '';
    let last = 0;
    let m;
    while ((m = re.exec(line)) !== null) {
      if (m.index > last) out += escHtml(line.slice(last, m.index));
      const full = m[0];
      if (m[1]) out += tok('string', full);
      else if (m[2]) {
        const up = full.toUpperCase();
        out += CSD_RES.has(up) ? tok('exec', full) : tok('type', full);
      } else if (m[3]) {
        const up = full.toUpperCase();
        if (CSD_VERBS.has(up)) out += tok('keyword', full);
        else if (CSD_RES.has(up)) out += tok('exec', full);
        else out += escHtml(full);
      } else if (m[4]) out += tok('number', full);
      last = re.lastIndex;
    }
    if (last < line.length) out += escHtml(line.slice(last));
    return out;
  }

  function highlightRexxLine(line) {
    const re = /(\/\*[\s\S]*?\*\/|--.*$)|('(?:''|[^'])*'|"(?:""|[^"])*")|(\b[A-Za-z_][A-Za-z0-9_]*)(?=\s*:)|(\b[A-Za-z][A-Za-z0-9_]*\b)|(\b\d+(?:\.\d+)?\b)/g;
    let out = '';
    let last = 0;
    let m;
    while ((m = re.exec(line)) !== null) {
      if (m.index > last) out += escHtml(line.slice(last, m.index));
      const full = m[0];
      if (m[1]) out += tok('comment', full);
      else if (m[2]) out += tok('string', full);
      else if (m[3]) out += tok('label', full);
      else if (m[4]) out += REXX_KW.has(full.toUpperCase()) ? tok('keyword', full) : escHtml(full);
      else if (m[5]) out += tok('number', full);
      last = re.lastIndex;
    }
    if (last < line.length) out += escHtml(line.slice(last));
    return out;
  }

  function highlightCodeChunk(seg, lang, isAreaAStart) {
    switch (lang) {
      case 'COBOL': return highlightCobolCodeSegment(seg, isAreaAStart);
      case 'JCL': return highlightJclLine(seg);
      case 'PL/I': return highlightPliLine(seg);
      case 'HLASM': return highlightHlasmLine(seg);
      case 'SQL': return highlightSqlLine(seg);
      case 'BMS':
      case 'MFS':
      case 'DBD':
      case 'PSB': return highlightBmsLine(seg);
      case 'CSD': return highlightCsdLine(seg);
      case 'REXX': return highlightRexxLine(seg);
      default: return escHtml(seg);
    }
  }

  // ---------- Cross-Reference Resolution against G.files ----------
  let xrefIndexGraphRef = null;
  let xrefByName = new Map();
  let filesByPath = new Map();

  function ensureFileIndex() {
    const G = getGraph();
    if (G === xrefIndexGraphRef && filesByPath.size) return;
    xrefIndexGraphRef = G;
    xrefByName = new Map();
    filesByPath = new Map();
    for (const f of G.files || []) {
      if (!f || !f.p) continue;
      filesByPath.set(f.p, f);
      const keys = new Set();
      if (f.name) keys.add(String(f.name).toUpperCase());
      const base = f.p.split('/').pop() || '';
      const stem = base.includes('.') ? base.slice(0, base.lastIndexOf('.')) : base;
      if (stem) keys.add(stem.toUpperCase());
      for (const key of keys) {
        if (!xrefByName.has(key)) xrefByName.set(key, []);
        xrefByName.get(key).push(f);
      }
    }
  }

  function resolveXrefTarget(name, kindHint, currentPath) {
    ensureFileIndex();
    const list = xrefByName.get(String(name || '').toUpperCase());
    if (!list || !list.length) return null;
    const filtered = list.filter((f) => f.p !== currentPath);
    if (!filtered.length) return null;
    if (kindHint) {
      const exact = filtered.find((f) => String(f.kind || '').toLowerCase() === kindHint);
      if (exact) return exact;
    }
    return filtered[0];
  }

  function scanUnquotedEnd(text, startIdx) {
    let i = startIdx;
    let inQ = '';
    while (i < text.length) {
      const ch = text[i];
      if (inQ) {
        if (ch === inQ) {
          if (text[i + 1] === inQ) { i += 2; continue; }
          inQ = '';
        }
      } else {
        if (ch === '\'' || ch === '"') inQ = ch;
        else if (ch === ' ' || ch === '\t') break;
      }
      i += 1;
    }
    return i;
  }

  // Mask comment spans with spaces of identical length so xref indices remain 1:1 with codeText.
  function maskCommentsForXref(codeText, lang) {
    if (!codeText) return '';
    const len = codeText.length;
    if (lang === 'COBOL') {
      let inQ = '';
      for (let i = 0; i < len; i++) {
        const ch = codeText[i];
        if (inQ) {
          if (ch === inQ) {
            if (codeText[i + 1] === inQ) { i += 1; continue; }
            inQ = '';
          }
        } else if (ch === '\'' || ch === '"') {
          inQ = ch;
        } else if (ch === '*' && codeText[i + 1] === '>') {
          return codeText.slice(0, i) + ' '.repeat(len - i);
        }
      }
      return codeText;
    }
    if (lang === 'PL/I') {
      let out = '';
      let inQ = '';
      let i = 0;
      while (i < len) {
        const ch = codeText[i];
        if (inQ) {
          out += ch;
          if (ch === inQ) {
            if (codeText[i + 1] === inQ) { out += codeText[i + 1]; i += 2; continue; }
            inQ = '';
          }
          i += 1;
        } else if (ch === '\'' || ch === '"') {
          inQ = ch;
          out += ch;
          i += 1;
        } else if (ch === '/' && codeText[i + 1] === '*') {
          const endIdx = codeText.indexOf('*/', i + 2);
          if (endIdx === -1) {
            out += ' '.repeat(len - i);
            break;
          }
          out += ' '.repeat(endIdx + 2 - i);
          i = endIdx + 2;
        } else {
          out += ch;
          i += 1;
        }
      }
      return out;
    }
    if (lang === 'HLASM' || lang === 'PSB' || lang === 'DBD' || lang === 'BMS' || lang === 'MFS') {
      if (codeText.startsWith('*') || (lang === 'HLASM' && codeText.startsWith('.*'))) {
        return ' '.repeat(len);
      }
      let i = 0;
      let op = '';
      // Optional col-1 label (unless token itself is an opcode/macro)
      if (codeText[0] !== ' ' && codeText[0] !== '\t') {
        while (i < len && codeText[i] !== ' ' && codeText[i] !== '\t') i += 1;
        const firstUp = codeText.slice(0, i).toUpperCase();
        if (HLASM_OPS.has(firstUp) || BMS_MACROS.has(firstUp)) {
          op = firstUp;
        }
      }
      if (!op) {
        while (i < len && (codeText[i] === ' ' || codeText[i] === '\t')) i += 1;
        const opStart = i;
        while (i < len && codeText[i] !== ' ' && codeText[i] !== '\t') i += 1;
        op = codeText.slice(opStart, i).toUpperCase();
      }
      // CICS/SQL EXEC statements in HLASM contain spaces inside the statement
      if (op === 'EXEC') return codeText;
      while (i < len && (codeText[i] === ' ' || codeText[i] === '\t')) i += 1;
      if (i >= len) return codeText;
      const operandEnd = scanUnquotedEnd(codeText, i);
      if (operandEnd < len) {
        return codeText.slice(0, operandEnd) + ' '.repeat(len - operandEnd);
      }
      return codeText;
    }
    if (lang === 'JCL') {
      if (codeText.startsWith('//*')) return ' '.repeat(len);
      if (!codeText.startsWith('//')) return codeText;
      let i = 2;
      if (i < len && codeText[i] !== ' ' && codeText[i] !== '\t') {
        while (i < len && codeText[i] !== ' ' && codeText[i] !== '\t') i += 1;
      }
      while (i < len && (codeText[i] === ' ' || codeText[i] === '\t')) i += 1;
      const tokStart = i;
      const tokEnd = scanUnquotedEnd(codeText, i);
      const firstTok = codeText.slice(tokStart, tokEnd).toUpperCase();
      let operandEnd = tokEnd;
      if (JCL_OPS.has(firstTok)) {
        i = tokEnd;
        while (i < len && (codeText[i] === ' ' || codeText[i] === '\t')) i += 1;
        operandEnd = i < len ? scanUnquotedEnd(codeText, i) : tokEnd;
      }
      if (operandEnd < len) {
        return codeText.slice(0, operandEnd) + ' '.repeat(len - operandEnd);
      }
      return codeText;
    }
    if (lang === 'CSD') {
      if (/^\s*\*/.test(codeText)) return ' '.repeat(len);
    }
    return codeText;
  }

  function findCrossRefSpans(codeText, lang, currentPath) {
    if (!codeText || !currentPath) return [];
    const cleanText = maskCommentsForXref(codeText, lang);
    if (!cleanText.trim()) return [];
    const spans = [];
    const patterns = [];
    if (lang === 'COBOL') {
      patterns.push({ re: /\bCOPY\s+(['"]?)([A-Za-z0-9$@#_-]+)\1/gi, kind: 'copybook' });
      patterns.push({ re: /\bEXEC\s+SQL\s+INCLUDE\s+(['"]?)([A-Za-z0-9$@#_-]+)\1/gi, kind: 'copybook' });
      patterns.push({ re: /\bCALL\s+(['"])([A-Za-z0-9$@#_-]+)\1/gi, kind: 'program' });
      patterns.push({ re: /\bPROGRAM\s*\(\s*(['"])([A-Za-z0-9$@#_-]+)\1\s*\)/gi, kind: 'program' });
      patterns.push({ re: /\bMAPSET\s*\(\s*(['"])([A-Za-z0-9$@#_-]+)\1\s*\)/gi, kind: 'bms' });
    } else if (lang === 'HLASM') {
      patterns.push({ re: /\bCOPY\s+(['"]?)([A-Za-z0-9$@#_-]+)\1/gi, kind: 'copybook' });
      patterns.push({ re: /\bCALL\s+(['"]?)([A-Za-z$@#][A-Za-z0-9$@#_-]*)\1/gi, kind: 'program' });
      if (/\b(?:LINK|XCTL)\b/i.test(cleanText)) {
        patterns.push({ re: /\bEP=()([A-Za-z$@#][A-Za-z0-9$@#_-]*)/gi, kind: 'program' });
      }
      patterns.push({ re: /\bPROGRAM\s*\(\s*(['"])([A-Za-z0-9$@#_-]+)\1\s*\)/gi, kind: 'program' });
      patterns.push({ re: /\bMAPSET\s*\(\s*(['"])([A-Za-z0-9$@#_-]+)\1\s*\)/gi, kind: 'bms' });
    } else if (lang === 'JCL') {
      patterns.push({ re: /\bPGM=()([A-Za-z0-9$@#_-]+)/gi, kind: 'program' });
      patterns.push({ re: /\bPROC=()([A-Za-z0-9$@#_-]+)/gi, kind: 'proc' });
      patterns.push({ re: /\bEXEC\s+()([A-Za-z$@#][A-Za-z0-9$@#_-]*)(?=\s|,|$)/gi, kind: 'proc' });
      patterns.push({ re: /\bMEMBER=()([A-Za-z0-9$@#_-]+)/gi, kind: '' });
    } else if (lang === 'PL/I') {
      patterns.push({ re: /%\s*INCLUDE\s+(['"]?)([A-Za-z0-9$@#_-]+)\1/gi, kind: 'copybook' });
      patterns.push({ re: /\bEXEC\s+SQL\s+INCLUDE\s+(['"]?)([A-Za-z0-9$@#_-]+)\1/gi, kind: 'copybook' });
      patterns.push({ re: /\bCALL\s+(['"]?)([A-Za-z$@#][A-Za-z0-9$@#_-]*)\1/gi, kind: 'program' });
      patterns.push({ re: /\bPROGRAM\s*\(\s*(['"])([A-Za-z0-9$@#_-]+)\1\s*\)/gi, kind: 'program' });
      patterns.push({ re: /\bMAPSET\s*\(\s*(['"])([A-Za-z0-9$@#_-]+)\1\s*\)/gi, kind: 'bms' });
    } else if (lang === 'CSD') {
      patterns.push({ re: /\bPROGRAM\s*\(\s*(['"]?)([A-Za-z0-9$@#_-]+)\1\s*\)/gi, kind: 'program' });
      patterns.push({ re: /\bMAPSET\s*\(\s*(['"]?)([A-Za-z0-9$@#_-]+)\1\s*\)/gi, kind: 'bms' });
    } else if (lang === 'PSB') {
      patterns.push({ re: /\bDBDNAME=()([A-Za-z0-9$@#_-]+)/gi, kind: 'dbd' });
    }
    for (const pat of patterns) {
      let m;
      pat.re.lastIndex = 0;
      while ((m = pat.re.exec(cleanText)) !== null) {
        const quote = m[1] || '';
        const sym = m[2];
        if (!sym) continue;
        // Skip JCL EXEC PGM=... / PROC=... matched by generic EXEC pattern
        if (pat.re.source.startsWith('\\bEXEC\\s+') && /^(?:PGM|PROC)$/i.test(sym)) continue;
        const target = resolveXrefTarget(sym, pat.kind, currentPath);
        if (!target) continue;
        const token = quote + sym + quote;
        const tokOffset = m[0].lastIndexOf(token);
        const start = m.index + tokOffset;
        const end = start + token.length;
        if (!spans.some((s) => !(end <= s.start || start >= s.end))) {
          spans.push({ start, end, path: target.p, name: target.name || sym, kind: pat.kind || target.kind || '' });
        }
      }
    }
    spans.sort((a, b) => a.start - b.start);
    return spans;
  }

  function renderCodeWithXrefs(seg, lang, currentPath, isAreaAStart) {
    const spans = currentPath ? findCrossRefSpans(seg, lang, currentPath) : [];
    if (!spans.length) return highlightCodeChunk(seg, lang, isAreaAStart);
    let out = '';
    let pos = 0;
    for (const sp of spans) {
      if (sp.start > pos) {
        out += highlightCodeChunk(seg.slice(pos, sp.start), lang, pos === 0 && isAreaAStart);
      }
      const raw = seg.slice(sp.start, sp.end);
      out += `<button type="button" class="zl-cv-xref" data-xref-path="${hk(sp.path)}" data-xref-name="${hk(sp.name)}" title="Open ${hk(sp.path)}">${escHtml(raw)}</button>`;
      pos = sp.end;
    }
    if (pos < seg.length) out += highlightCodeChunk(seg.slice(pos), lang, false);
    return out;
  }

  function highlightLine(line, lang, currentPath, isFixedOverride) {
    const raw = String(line ?? '');
    if (!raw) return ' ';
    const useFixed = lang === 'COBOL'
      && (typeof isFixedOverride === 'boolean' ? isFixedOverride : isLikelyFixedCobol(raw));
    if (useFixed) {
      if (raw.length <= 6) {
        return `<span class="zl-cv-seq">${escHtml(raw)}</span>`;
      }
      const seq = raw.slice(0, 6);
      const ind = raw.slice(6, 7);
      const code = raw.slice(7, 72);
      const idArea = raw.slice(72);
      let html = `<span class="zl-cv-seq">${escHtml(seq)}</span>`;
      if (ind === '*' || ind === '/') {
        html += tok('comment', ind + code);
      } else {
        if (ind === 'D' || ind === 'd' || ind === '-') html += tok('meta', ind);
        else html += escHtml(ind);
        html += renderCodeWithXrefs(code, 'COBOL', currentPath, true);
      }
      if (idArea) html += `<span class="zl-cv-id">${escHtml(idArea)}</span>`;
      return html;
    }
    return renderCodeWithXrefs(raw, lang, currentPath, lang === 'COBOL' && !useFixed);
  }

  function highlightText(text, langHint) {
    const lang = detectLang(langHint, '', '');
    const rawLines = String(text ?? '').split(/\r\n|\n|\r/);
    const isFixed = lang === 'COBOL'
      ? (rawLines.length > 1 ? detectFixedCobolFile(rawLines) : isLikelyFixedCobol(rawLines[0] || ''))
      : false;
    return rawLines.map((ln) => highlightLine(ln, lang, '', lang === 'COBOL' ? isFixed : undefined)).join('\n');
  }

  // ---------- Pure Helpers: COPY/INCLUDE Peek, Boundaries, Bindings, Deep Links, Git Diff ----------
  function extractCobolCodeArea(rawLine, isFixed) {
    const raw = String(rawLine ?? '');
    if (!raw) return '';
    if (isFixed) {
      if (raw.length <= 6) return '';
      const ind = raw[6];
      if (ind === '*' || ind === '/') return '';
      return maskCommentsForXref(raw.slice(7, 72), 'COBOL');
    }
    if (/^\s*\*/.test(raw)) return '';
    return maskCommentsForXref(raw, 'COBOL');
  }

  function detectIncludeOnLine(rawLine, lang, currentPath, isFixed) {
    const raw = String(rawLine ?? '');
    if (!raw) return null;
    let clean = '';
    let match = null;
    let hasReplacing = false;
    let replacingText = '';
    if (lang === 'COBOL') {
      clean = extractCobolCodeArea(raw, isFixed);
      if (!clean.trim()) return null;
      match = clean.match(/\bCOPY\s+(['"]?)([A-Za-z0-9$@#_-]+)\1/i)
        || clean.match(/\bEXEC\s+SQL\s+INCLUDE\s+(['"]?)([A-Za-z0-9$@#_-]+)\1/i);
      if (match) {
        const rep = clean.match(/\bREPLACING\b(.*)$/i);
        if (rep) {
          hasReplacing = true;
          replacingText = String(rep[1] || '').trim().slice(0, 80);
        }
      }
    } else if (lang === 'PL/I') {
      clean = maskCommentsForXref(raw, 'PL/I');
      if (!clean.trim()) return null;
      match = clean.match(/%\s*INCLUDE\s+(['"]?)([A-Za-z0-9$@#_-]+)\1/i)
        || clean.match(/\bEXEC\s+SQL\s+INCLUDE\s+(['"]?)([A-Za-z0-9$@#_-]+)\1/i);
    } else {
      return null;
    }
    if (!match || !match[2]) return null;
    const member = String(match[2]).trim();
    const target = resolveXrefTarget(member, 'copybook', currentPath);
    return {
      member,
      path: target ? target.p : '',
      kind: 'copybook',
      hasReplacing,
      replacingText,
    };
  }

  function detectCobolBoundary(rawLine, isFixed) {
    const clean = extractCobolCodeArea(rawLine, isFixed);
    if (!clean.trim()) return null;
    const mCall = clean.match(/\bCALL\s+(['"]?)([A-Za-z0-9$@#_-]+)\1/i);
    if (mCall && mCall[2]) {
      return { boundary: 'CALL', target: String(mCall[2]) };
    }
    const mCics = clean.match(/\bEXEC\s+CICS\s+([A-Za-z0-9-]+)/i);
    if (mCics && mCics[1]) {
      return { boundary: 'CICS', target: String(mCics[1]).toUpperCase() };
    }
    const mSql = clean.match(/\bEXEC\s+SQL\s+([A-Za-z0-9-]+)/i);
    if (mSql && mSql[1]) {
      const verb = String(mSql[1]).toUpperCase();
      if (verb !== 'INCLUDE' && verb !== 'BEGIN' && verb !== 'END') {
        return { boundary: 'SQL', target: verb };
      }
    }
    return null;
  }

  const JCL_SKIP_DDS = new Set(['SYSIN', 'SYSOUT', 'STEPLIB', 'JOBLIB', 'SYSPRINT', 'SYSDUMP', 'SYSUDUMP', 'SYSABEND', 'CEEDUMP']);

  function extractFallbackJclDds(lines, startLine) {
    const out = [];
    let curStep = '';
    let curPgm = '';
    for (let i = 0; i < lines.length; i++) {
      const raw = String(lines[i] ?? '');
      if (raw.startsWith('//*') || !raw.startsWith('//')) continue;
      const mExec = raw.match(/^\/\/([A-Za-z$@#][A-Za-z0-9$@#]*)?\s+EXEC\s+.*?\bPGM=([A-Za-z$@#][A-Za-z0-9$@#_-]*)/i);
      if (mExec) {
        curStep = mExec[1] ? mExec[1].toUpperCase() : '';
        curPgm = mExec[2].toUpperCase();
        continue;
      }
      if (/^\/\/[A-Za-z$@#]?[A-Za-z0-9$@#]*\s+EXEC\s+/i.test(raw)) {
        curStep = '';
        curPgm = '';
        continue;
      }
      if (!curPgm) continue;
      const mDd = raw.match(/^\/\/([A-Za-z$@#][A-Za-z0-9$@#]*)\s+DD\s+(.*)$/i);
      if (!mDd) continue;
      const dd = mDd[1].toUpperCase();
      if (JCL_SKIP_DDS.has(dd)) continue;
      const mDsn = mDd[2].match(/\b(?:DSN|DSNAME)=([^,\s]+)/i);
      if (!mDsn) continue;
      out.push({ step: curStep, pgm: curPgm, dd, dsn: mDsn[1], line: startLine + i });
    }
    return out;
  }

  function extractFallbackCobolAssigns(lines, startLine, isFixed) {
    const out = [];
    let pendingSelect = '';
    let pendingLine = 0;
    for (let i = 0; i < lines.length; i++) {
      const code = extractCobolCodeArea(lines[i], isFixed);
      if (!code.trim()) continue;
      const both = code.match(/\bSELECT\s+(?:OPTIONAL\s+)?([A-Za-z0-9-]+)\s+ASSIGN\s+(?:TO\s+)?(['"]?)([A-Za-z0-9$@#_-]+)\2/i);
      if (both) {
        const rawDd = both[3].replace(/^(?:UT|DA|UR|S)-(?:S-|D-|I-|R-)?/i, '');
        out.push({ fileName: both[1].toUpperCase(), dd: rawDd.toUpperCase(), line: startLine + i });
        pendingSelect = '';
        continue;
      }
      const selOnly = code.match(/\bSELECT\s+(?:OPTIONAL\s+)?([A-Za-z0-9-]+)\b/i);
      if (selOnly) {
        pendingSelect = selOnly[1].toUpperCase();
        pendingLine = startLine + i;
        continue;
      }
      if (pendingSelect) {
        const asg = code.match(/\bASSIGN\s+(?:TO\s+)?(['"]?)([A-Za-z0-9$@#_-]+)\1/i);
        if (asg) {
          const rawDd = asg[2].replace(/^(?:UT|DA|UR|S)-(?:S-|D-|I-|R-)?/i, '');
          out.push({ fileName: pendingSelect, dd: rawDd.toUpperCase(), line: startLine + i || pendingLine });
          pendingSelect = '';
        } else if (code.includes('.')) {
          pendingSelect = '';
        }
      }
    }
    return out;
  }

  function parseHashParams(rawHash) {
    const str = String(rawHash || '').replace(/^#/, '');
    const out = [];
    if (!str) return out;
    for (const part of str.split('&')) {
      if (!part) continue;
      const eq = part.indexOf('=');
      const rawK = eq === -1 ? part : part.slice(0, eq);
      const rawV = eq === -1 ? '' : part.slice(eq + 1);
      let k = rawK;
      let v = rawV;
      try { k = decodeURIComponent(rawK.replace(/\+/g, ' ')); } catch {}
      try { v = decodeURIComponent(rawV.replace(/\+/g, ' ')); } catch {}
      out.push([k, v]);
    }
    return out;
  }

  function formatHashParams(entries) {
    const parts = [];
    for (const [k, v] of entries) {
      if (!k) continue;
      const ek = encodeURIComponent(k);
      const ev = (k === 'code' || k === 'detail')
        ? encodeURIComponent(v).replace(/%2F/gi, '/')
        : encodeURIComponent(v);
      parts.push(`${ek}=${ev}`);
    }
    return parts.length ? '#' + parts.join('&') : '';
  }

  function buildDeepLinkHash(baseHash, path, startLine, endLine) {
    const entries = parseHashParams(baseHash).filter(([k]) => k !== 'code' && k !== 'line' && k !== 'end');
    if (path) {
      entries.push(['code', path]);
      const ln = Math.floor(Number(startLine) || 0);
      const end = Math.floor(Number(endLine) || 0);
      if (ln > 0) {
        entries.push(['line', String(ln)]);
        if (end > ln) entries.push(['end', String(end)]);
      }
    }
    return formatHashParams(entries);
  }

  function readDeepLinkFromHash(rawHash) {
    const entries = parseHashParams(rawHash);
    let code = '';
    let line = 0;
    let endLine = 0;
    for (const [k, v] of entries) {
      if (k === 'code') code = normalizePath(v);
      else if (k === 'line') line = Math.max(0, parseInt(v, 10) || 0);
      else if (k === 'end') endLine = Math.max(0, parseInt(v, 10) || 0);
    }
    return { code, line, endLine };
  }

  function normalizeGitDiff(data) {
    if (!data || !data.available) return null;
    const addedSet = new Set((Array.isArray(data.added) ? data.added : []).map(Number).filter((n) => n > 0));
    const modifiedSet = new Set((Array.isArray(data.modified) ? data.modified : []).map(Number).filter((n) => n > 0));
    const deletedAfterSet = new Set((Array.isArray(data.deletedAfter) ? data.deletedAfter : []).map(Number).filter((n) => n >= 0));
    const hunks = Array.isArray(data.hunks) ? data.hunks : [];
    const removedBefore = new Map();
    const removedAfter = new Map();
    let deletedCount = 0;
    for (const hkItem of hunks) {
      const oldLines = Array.isArray(hkItem && hkItem.oldLines) ? hkItem.oldLines : [];
      if (!oldLines.length) continue;
      deletedCount += oldLines.length;
      const newCount = Number(hkItem.newCount) || 0;
      const newStart = Math.max(0, Number(hkItem.newStart) || 0);
      if (newCount > 0 || newStart === 0) {
        const anchor = Math.max(1, newStart);
        if (!removedBefore.has(anchor)) removedBefore.set(anchor, []);
        removedBefore.get(anchor).push(oldLines);
      } else {
        if (!removedAfter.has(newStart)) removedAfter.set(newStart, []);
        removedAfter.get(newStart).push(oldLines);
      }
    }
    return {
      available: true,
      path: String(data.path || ''),
      base: String(data.base || 'HEAD'),
      status: String(data.status || 'clean'),
      addedSet,
      modifiedSet,
      deletedAfterSet,
      removedBefore,
      removedAfter,
      hunks,
      addedCount: addedSet.size,
      modifiedCount: modifiedSet.size,
      deletedCount,
    };
  }

  // ---------- Search Highlighting inside Rendered Line HTML ----------
  // Safely wraps exact raw character ranges inside already-escaped HTML across tag boundaries.
  function compileFindRegex(query, caseSensitive, isRegex) {
    if (!query || !isRegex) return { re: null, error: '' };
    try {
      return { re: new RegExp(query, caseSensitive ? 'g' : 'gi'), error: '' };
    } catch {
      return { re: null, error: 'Invalid regex' };
    }
  }

  function applyFindMarks(lineHtml, rawLine, query, caseSensitive, activeMatchOffset, isRegex) {
    if (!query || !rawLine) return lineHtml;
    const ranges = [];
    if (isRegex) {
      const compiled = compileFindRegex(query, caseSensitive, true);
      if (!compiled.re) return lineHtml;
      const re = compiled.re;
      let m;
      while ((m = re.exec(rawLine)) !== null) {
        if (!m[0].length) {
          re.lastIndex += 1;
          if (re.lastIndex > rawLine.length) break;
          continue;
        }
        ranges.push({ start: m.index, end: m.index + m[0].length, isCur: m.index === activeMatchOffset });
        if (ranges.length >= 200) break;
      }
    } else {
      const needle = caseSensitive ? query : query.toLowerCase();
      const nLen = needle.length;
      if (!nLen) return lineHtml;
      const hay = caseSensitive ? rawLine : rawLine.toLowerCase();
      let p = 0;
      let found;
      while ((found = hay.indexOf(needle, p)) !== -1) {
        ranges.push({ start: found, end: found + nLen, isCur: found === activeMatchOffset });
        p = found + nLen;
      }
    }
    if (!ranges.length) return lineHtml;

    let out = '';
    let i = 0;
    let rawOffset = 0;
    let rIdx = 0;
    const len = lineHtml.length;
    while (i < len) {
      if (lineHtml[i] === '<') {
        const gt = lineHtml.indexOf('>', i);
        if (gt === -1) { out += lineHtml.slice(i); break; }
        out += lineHtml.slice(i, gt + 1);
        i = gt + 1;
        continue;
      }
      const nextTag = lineHtml.indexOf('<', i);
      const chunk = nextTag === -1 ? lineHtml.slice(i) : lineHtml.slice(i, nextTag);
      i = nextTag === -1 ? len : nextTag;
      const decoded = chunk
        .replace(/&lt;/g, '<')
        .replace(/&gt;/g, '>')
        .replace(/&quot;/g, '"')
        .replace(/&#39;/g, "'")
        .replace(/&amp;/g, '&');
      const segStart = rawOffset;
      const segEnd = rawOffset + decoded.length;
      rawOffset = segEnd;

      while (rIdx < ranges.length && ranges[rIdx].end <= segStart) rIdx++;
      if (rIdx >= ranges.length || ranges[rIdx].start >= segEnd) {
        out += chunk;
        continue;
      }
      let cursor = segStart;
      let k = rIdx;
      while (k < ranges.length && ranges[k].start < segEnd) {
        const mStart = Math.max(cursor, ranges[k].start);
        const mEnd = Math.min(segEnd, ranges[k].end);
        if (mStart > cursor) out += escHtml(decoded.slice(cursor - segStart, mStart - segStart));
        if (mEnd > mStart) {
          out += `<mark class="zl-cv-mark${ranges[k].isCur ? ' is-cur' : ''}">${escHtml(decoded.slice(mStart - segStart, mEnd - segStart))}</mark>`;
          cursor = mEnd;
        }
        if (ranges[k].end <= segEnd) k++;
        else break;
      }
      if (cursor < segEnd) out += escHtml(decoded.slice(cursor - segStart));
      rIdx = k;
    }
    return out;
  }

  // ---------- Embedded Excerpt Lookup (Offline / Static Fallback) ----------
  function findEmbeddedExcerpt(path, opts) {
    if (opts && typeof opts.embeddedText === 'string' && opts.embeddedText.length > 0) {
      return {
        text: opts.embeddedText,
        startLine: Math.max(1, Number(opts.embeddedLine) || 1),
        truncated: true,
        sourceLabel: 'Embedded excerpt',
      };
    }
    const G = getGraph();
    for (const ds of G.datasets || []) {
      for (const lay of ds.layouts || []) {
        const src = lay && lay.source;
        if (src && typeof src.text === 'string' && src.text.length > 0 && normalizePath(src.path) === path) {
          return {
            text: src.text,
            startLine: Math.max(1, Number(src.line) || 1),
            truncated: Boolean(src.more),
            sourceLabel: `Dataset layout excerpt (${ds.name || 'dataset'})`,
          };
        }
      }
    }
    for (const dr of G.devres || []) {
      const sch = dr && dr.schema;
      if (sch && typeof sch.text === 'string' && sch.text.length > 0) {
        const sp = normalizePath(sch.source || dr.file || '');
        if (sp === path) {
          return {
            text: sch.text,
            startLine: 1,
            truncated: true,
            sourceLabel: `Schema excerpt (${dr.name || dr.kind || 'resource'})`,
          };
        }
      }
    }
    return null;
  }

  function buildFallbackOutline(path) {
    ensureFileIndex();
    const f = filesByPath.get(path);
    const out = [];
    const seen = new Set();
    if (f && Array.isArray(f.s)) {
      for (const sym of f.s) {
        if (!Array.isArray(sym) || !sym[0]) continue;
        const line = Math.max(1, Number(sym[2]) || 1);
        const key = `${sym[0]}@${line}`;
        if (seen.has(key)) continue;
        seen.add(key);
        out.push({ name: String(sym[0]), kind: String(sym[1] || 'symbol'), line });
      }
    }
    const G = getGraph();
    const rules = G.rules && G.rules[path] && Array.isArray(G.rules[path].rules) ? G.rules[path].rules : [];
    for (const r of rules) {
      if (r && r[4] && r[2]) {
        const line = Math.max(1, Number(r[2]) || 1);
        const key = `${r[4]}@${line}`;
        if (seen.has(key)) continue;
        seen.add(key);
        out.push({ name: String(r[4]), kind: 'paragraph', line });
      }
    }
    out.sort((a, b) => a.line - b.line);
    return out;
  }

  // ---------- Icons (inline SVG, CSP-safe) ----------
  const ICO = {
    code: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>',
    back: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m15 18-6-6 6-6"/></svg>',
    fwd: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 18 6-6-6-6"/></svg>',
    find: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>',
    outline: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/><line x1="8" y1="18" x2="21" y2="18"/><line x1="3" y1="6" x2="3.01" y2="6"/><line x1="3" y1="12" x2="3.01" y2="12"/><line x1="3" y1="18" x2="3.01" y2="18"/></svg>',
    copy: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
    external: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>',
    dockRight: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><line x1="15" y1="3" x2="15" y2="21"/></svg>',
    dockBottom: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><line x1="3" y1="15" x2="21" y2="15"/></svg>',
    fullscreen: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/></svg>',
    exitFs: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 14 10 14 10 20"/><polyline points="20 10 14 10 14 4"/><line x1="14" y1="10" x2="21" y2="3"/><line x1="3" y1="21" x2="10" y2="14"/></svg>',
    close: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>',
    up: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m18 15-6-6-6 6"/></svg>',
    down: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m6 9 6 6 6-6"/></svg>',
    gotoLine: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><line x1="4" y1="9" x2="20" y2="9"/><line x1="4" y1="15" x2="20" y2="15"/><line x1="10" y1="3" x2="8" y2="21"/><line x1="16" y1="3" x2="14" y2="21"/></svg>',
    cols: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><line x1="9" y1="4" x2="9" y2="20"/><line x1="17" y1="4" x2="17" y2="20"/></svg>',
    reload: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/></svg>',
    wrap: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><line x1="3" y1="6" x2="21" y2="6"/><path d="M3 12h15a3 3 0 1 1 0 6h-4"/><polyline points="16 16 14 18 16 20"/><line x1="3" y1="18" x2="10" y2="18"/></svg>',
    download: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>',
    chevDown: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m6 9 6 6 6-6"/></svg>',
    link: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>',
    split: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><line x1="12" y1="3" x2="12" y2="21"/></svg>',
    swap: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="17 1 21 5 17 9"/><path d="M3 11V9a4 4 0 0 1 4-4h14"/><polyline points="7 23 3 19 7 15"/><path d="M21 13v2a4 4 0 0 1-4 4H3"/></svg>',
    ask: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
    flask: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9 3h6"/><path d="M10 3v6l-5 9a2 2 0 0 0 1.7 3h10.6a2 2 0 0 0 1.7-3l-5-9V3"/><path d="M8.5 14h7"/></svg>',
    searchRepo: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/><line x1="8" y1="11" x2="14" y2="11"/><line x1="11" y1="8" x2="11" y2="14"/></svg>',
    more: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/><circle cx="5" cy="12" r="1"/></svg>',
    ego: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><circle cx="4" cy="7" r="2"/><circle cx="4" cy="17" r="2"/><circle cx="20" cy="7" r="2"/><circle cx="20" cy="17" r="2"/><line x1="6" y1="8" x2="9.4" y2="10.4"/><line x1="6" y1="16" x2="9.4" y2="13.6"/><line x1="14.6" y1="10.4" x2="18" y2="8"/><line x1="14.6" y1="13.6" x2="18" y2="16"/></svg>',
    sequence: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="5" height="4" rx="1"/><rect x="16" y="3" width="5" height="4" rx="1"/><line x1="5.5" y1="7" x2="5.5" y2="21"/><line x1="18.5" y1="7" x2="18.5" y2="21"/><line x1="6" y1="11.5" x2="17.5" y2="11.5"/><polyline points="14.5 9.5 17.5 11.5 14.5 13.5"/><line x1="18" y1="17" x2="6.5" y2="17"/><polyline points="9.5 15 6.5 17 9.5 19"/></svg>',
    contract: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="7 8 3 12 7 16"/><polyline points="17 8 21 12 17 16"/><line x1="3" y1="12" x2="21" y2="12"/></svg>',
    paraTree: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="4" rx="1"/><rect x="14" y="10" width="7" height="4" rx="1"/><rect x="14" y="17" width="7" height="4" rx="1"/><path d="M6.5 7v12h7.5"/><path d="M6.5 12h7.5"/></svg>',
    dataFlow: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="5" cy="6" r="2.5"/><circle cx="19" cy="6" r="2.5"/><circle cx="12" cy="18" r="2.5"/><path d="M7.5 6h9"/><path d="m14 3.8 2.5 2.2-2.5 2.2"/><path d="M6.3 8.2 10.6 15.8"/><path d="M17.7 8.2 13.4 15.8"/></svg>',
  };

  // ---------- Inject CSS (Catppuccin Frappé + Light theme, WCAG AA >= 4.5:1) ----------
  const FONT_SIZE_MIN = 11;
  const FONT_SIZE_MAX = 18;
  const FONT_SIZE_DEFAULT = 13;
  function clampFontSize(v) {
    const n = Math.round(Number(v));
    if (!Number.isFinite(n) || n <= 0) return FONT_SIZE_DEFAULT;
    return Math.max(FONT_SIZE_MIN, Math.min(FONT_SIZE_MAX, n));
  }
  function lineHeightFor(fs) {
    return Math.round(clampFontSize(fs) * 1.54);
  }
  const LINE_HEIGHT_PX = lineHeightFor(FONT_SIZE_DEFAULT);
  const style = document.createElement('style');
  style.id = 'zl-code-viewer-style';
  style.textContent = `
:root {
  --zl-cv-fs: ${FONT_SIZE_DEFAULT}px;
  --zl-cv-lh: ${LINE_HEIGHT_PX}px;
  --zl-cv-bg: #232634;
  --zl-cv-surface: #292c3c;
  --zl-cv-surface2: #303446;
  --zl-cv-border: rgba(198, 208, 245, .14);
  --zl-cv-border2: rgba(198, 208, 245, .24);
  --zl-cv-text: #c6d0f5;
  --zl-cv-muted: #a5adce;
  --zl-cv-ln: #949cbb;
  --zl-cv-hl-bg: rgba(140, 170, 238, .18);
  --zl-cv-hl-border: #8caaee;
  --zl-cv-sel-bg: rgba(186, 187, 241, .22);
  --zl-cv-guide: rgba(198, 208, 245, .11);
  --zl-cv-guide-72: rgba(239, 159, 118, .28);
  --zl-tok-comment: #949cbb;
  --zl-tok-keyword: #ca9ee6;
  --zl-tok-exec: #ef9f76;
  --zl-tok-string: #a6d189;
  --zl-tok-number: #e5c890;
  --zl-tok-heading: #8caaee;
  --zl-tok-label: #81c8be;
  --zl-tok-type: #99d1db;
  --zl-tok-var: #f4b8e4;
  --zl-tok-op: #8caaee;
  --zl-tok-meta: #ef9f76;
}
:root[data-theme="light"] {
  --zl-cv-bg: #ffffff;
  --zl-cv-surface: #f4f6fa;
  --zl-cv-surface2: #e9edf5;
  --zl-cv-border: rgba(30, 41, 59, .14);
  --zl-cv-border2: rgba(30, 41, 59, .24);
  --zl-cv-text: #1e293b;
  --zl-cv-muted: #475569;
  --zl-cv-ln: #5b677a;
  --zl-cv-hl-bg: rgba(37, 99, 235, .12);
  --zl-cv-hl-border: #2563eb;
  --zl-cv-sel-bg: rgba(79, 70, 229, .14);
  --zl-cv-guide: rgba(30, 41, 59, .10);
  --zl-cv-guide-72: rgba(180, 83, 9, .32);
  --zl-tok-comment: #5c6678;
  --zl-tok-keyword: #7c3aed;
  --zl-tok-exec: #b45309;
  --zl-tok-string: #15803d;
  --zl-tok-number: #a16207;
  --zl-tok-heading: #1d4ed8;
  --zl-tok-label: #0f766e;
  --zl-tok-type: #0369a1;
  --zl-tok-var: #be185d;
  --zl-tok-op: #1d4ed8;
  --zl-tok-meta: #b45309;
}

/* Syntax token classes (also reusable by inline .zl-code-block via highlightText) */
.zl-tok-comment { color: var(--zl-tok-comment); font-style: italic; }
.zl-tok-keyword { color: var(--zl-tok-keyword); font-weight: 500; }
.zl-tok-exec { color: var(--zl-tok-exec); font-weight: 600; }
.zl-tok-string { color: var(--zl-tok-string); }
.zl-tok-number { color: var(--zl-tok-number); }
.zl-tok-heading { color: var(--zl-tok-heading); font-weight: 700; }
.zl-tok-label { color: var(--zl-tok-label); font-weight: 600; }
.zl-tok-type { color: var(--zl-tok-type); }
.zl-tok-var { color: var(--zl-tok-var); }
.zl-tok-op { color: var(--zl-tok-op); font-weight: 600; }
.zl-tok-meta { color: var(--zl-tok-meta); font-weight: 600; }

/* Backdrop (only visible in fullscreen / mobile modal) */
#zl-code-backdrop {
  position: fixed;
  inset: 0;
  background: var(--scrim-2, rgba(35, 38, 52, .72));
  z-index: 1009;
  opacity: 0;
  visibility: hidden;
  pointer-events: none;
  transition: opacity 180ms ease, visibility 0s linear 180ms;
}
#zl-code-backdrop.is-open {
  opacity: 1;
  visibility: visible;
  pointer-events: auto;
  transition: opacity 180ms ease, visibility 0s linear 0s;
}

/* Drawer shell */
#zl-code-drawer {
  position: fixed;
  display: flex;
  flex-direction: column;
  background: var(--zl-cv-surface);
  color: var(--zl-cv-text);
  border: 1px solid var(--zl-cv-border2);
  box-shadow: -8px 0 32px rgba(0, 0, 0, .38);
  z-index: 50;
  font-family: var(--font, Inter, system-ui, -apple-system, sans-serif);
  font-size: 13px;
  overscroll-behavior: contain;
  container-type: inline-size;
  opacity: 0;
  pointer-events: none;
  will-change: transform, opacity;
  transition: transform 200ms cubic-bezier(.22, 1, .36, 1), opacity 170ms ease;
}
#zl-code-drawer[hidden] { display: none !important; }
#zl-code-drawer [hidden] { display: none !important; }
#zl-code-drawer.is-dock-right {
  top: 0;
  right: 0;
  bottom: 0;
  left: auto;
  width: var(--zl-cv-w, min(680px, 54vw));
  max-width: 92vw;
  border-top: 0;
  border-right: 0;
  border-bottom: 0;
  transform: translate3d(28px, 0, 0);
}
#zl-code-drawer.is-dock-bottom {
  left: var(--zl-side-w, 0px);
  right: 0;
  bottom: 0;
  top: auto;
  height: var(--zl-cv-h, 45vh);
  max-height: 86vh;
  border-left: 0;
  border-right: 0;
  border-bottom: 0;
  box-shadow: 0 -8px 32px rgba(0, 0, 0, .38);
  transform: translate3d(0, 28px, 0);
}
body:not(.zl-has-sidebar) #zl-code-drawer.is-dock-bottom { left: 0; }
#zl-code-drawer.is-fullscreen {
  inset: 0;
  width: 100vw;
  height: 100vh;
  max-width: none;
  max-height: none;
  border: 0;
  z-index: 1010;
  box-shadow: none;
  transform: scale(0.985);
}
#zl-code-drawer.is-open {
  opacity: 1;
  transform: none;
  pointer-events: auto;
}
#zl-code-drawer.zl-cv-above-overlay { z-index: 1010; }
#zl-code-drawer.zl-cv-above-overlay.is-dock-bottom { left: 0; }
#zl-code-drawer *:focus-visible {
  outline: 2px solid var(--frappe-lavender, #babbf1);
  outline-offset: 1px;
}

/* Resize handle */
.zl-cv-resize {
  position: absolute;
  z-index: 5;
  touch-action: none;
}
#zl-code-drawer.is-dock-right .zl-cv-resize {
  top: 0;
  bottom: 0;
  left: -4px;
  width: 9px;
  cursor: ew-resize;
}
#zl-code-drawer.is-dock-bottom .zl-cv-resize {
  left: 0;
  right: 0;
  top: -4px;
  height: 9px;
  cursor: ns-resize;
}
.zl-cv-resize::after {
  content: '';
  position: absolute;
  background: transparent;
  transition: background 140ms ease;
}
#zl-code-drawer.is-dock-right .zl-cv-resize::after {
  top: 0; bottom: 0; left: 3px; width: 3px;
}
#zl-code-drawer.is-dock-bottom .zl-cv-resize::after {
  left: 0; right: 0; top: 3px; height: 3px;
}
.zl-cv-resize:hover::after,
.zl-cv-resize.is-dragging::after {
  background: var(--frappe-lavender, #babbf1);
}
#zl-code-drawer.is-fullscreen .zl-cv-resize { display: none; }

/* Header & Toolbar */
.zl-cv-hdr {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px 8px 12px;
  background: var(--zl-cv-surface);
  border-bottom: 1px solid var(--zl-cv-border);
  flex: none;
  min-height: 44px;
}
.zl-cv-nav {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  flex: none;
}
.zl-cv-title-wrap {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.zl-cv-crumb {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: 100%;
  min-width: 0;
  padding: 2px 6px 2px 2px;
  margin: -2px 0 -2px -2px;
  border: 1px solid transparent;
  border-radius: 6px;
  background: transparent;
  color: inherit;
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 12.5px;
  line-height: 1.3;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: pointer;
  text-align: left;
}
.zl-cv-crumb:hover {
  background: var(--zl-cv-surface2);
  border-color: var(--zl-cv-border);
}
.zl-cv-crumb-dir { color: var(--zl-cv-muted); overflow: hidden; text-overflow: ellipsis; }
.zl-cv-crumb-name { color: var(--zl-cv-text); font-weight: 600; flex: none; }
.zl-cv-crumb-chev { display: inline-flex; color: var(--zl-cv-muted); flex: none; }
.zl-cv-crumb-chev svg { width: 12px; height: 12px; }
.zl-cv-badges {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
}
.zl-cv-badge {
  font-size: 10.5px;
  font-weight: 600;
  line-height: 1.2;
  padding: 1px 6px;
  border-radius: 5px;
  background: var(--zl-cv-surface2);
  color: var(--zl-cv-muted);
  border: 1px solid var(--zl-cv-border);
  white-space: nowrap;
}
.zl-cv-badge.is-lang {
  color: var(--frappe-blue, #8caaee);
  border-color: rgba(140, 170, 238, .30);
}
.zl-cv-badge.is-outside {
  color: var(--frappe-peach, #ef9f76);
  border-color: rgba(239, 159, 118, .38);
  background: rgba(239, 159, 118, .12);
}
.zl-cv-badge.is-pill {
  cursor: pointer;
  font-family: inherit;
  transition: background 120ms ease, border-color 120ms ease;
}
.zl-cv-badge.is-pill.is-rule {
  color: var(--frappe-teal, #81c8be);
  border-color: rgba(129, 200, 190, .38);
  background: rgba(129, 200, 190, .12);
}
.zl-cv-badge.is-pill.is-rule:hover { background: rgba(129, 200, 190, .24); }
.zl-cv-badge.is-pill.is-issue {
  color: var(--frappe-peach, #ef9f76);
  border-color: rgba(239, 159, 118, .40);
  background: rgba(239, 159, 118, .14);
}
.zl-cv-badge.is-pill.is-issue.is-sev-high {
  color: var(--frappe-red, #e78284);
  border-color: rgba(231, 130, 132, .45);
  background: rgba(231, 130, 132, .14);
}
.zl-cv-badge.is-pill.is-issue.is-sev-low {
  color: var(--frappe-lavender, #babbf1);
  border-color: rgba(186, 187, 241, .40);
  background: rgba(186, 187, 241, .14);
}
.zl-cv-badge.is-pill.is-issue:hover { filter: brightness(1.12); }
.zl-cv-badge.is-pill.is-dyn {
  color: var(--frappe-yellow, #e5c890);
  border-color: rgba(229, 200, 144, .42);
  background: rgba(229, 200, 144, .14);
}
.zl-cv-badge.is-pill.is-dyn:hover { background: rgba(229, 200, 144, .24); }
:root[data-theme="light"] .zl-cv-badge.is-outside { color: #b45309; background: rgba(180, 83, 9, .10); border-color: rgba(180, 83, 9, .28); }
:root[data-theme="light"] .zl-cv-badge.is-pill.is-rule { color: #0f766e; background: rgba(15, 118, 110, .10); border-color: rgba(15, 118, 110, .28); }
:root[data-theme="light"] .zl-cv-badge.is-pill.is-issue { color: #b45309; background: rgba(180, 83, 9, .10); border-color: rgba(180, 83, 9, .28); }
:root[data-theme="light"] .zl-cv-badge.is-pill.is-issue.is-sev-high { color: #dc2626; background: rgba(220, 38, 38, .10); border-color: rgba(220, 38, 38, .28); }
:root[data-theme="light"] .zl-cv-badge.is-pill.is-issue.is-sev-low { color: #4f46e5; background: rgba(79, 70, 229, .10); border-color: rgba(79, 70, 229, .28); }
:root[data-theme="light"] .zl-cv-badge.is-pill.is-dyn { color: #b45309; background: rgba(217, 119, 6, .11); border-color: rgba(217, 119, 6, .32); }
.zl-cv-actions {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  flex: none;
}
.zl-cv-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  min-width: 28px;
  height: 28px;
  padding: 0 7px;
  border: 1px solid transparent;
  border-radius: 6px;
  background: transparent;
  color: var(--zl-cv-muted);
  font: inherit;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  text-decoration: none;
  white-space: nowrap;
}
.zl-cv-btn svg { width: 14px; height: 14px; flex: none; }
.zl-cv-btn:hover:not(:disabled) {
  background: var(--zl-cv-surface2);
  color: var(--zl-cv-text);
  border-color: var(--zl-cv-border);
}
.zl-cv-btn[aria-pressed="true"],
.zl-cv-btn.is-active {
  background: rgba(186, 187, 241, .16);
  color: var(--frappe-lavender, #babbf1);
  border-color: rgba(186, 187, 241, .35);
}
.zl-cv-btn:disabled { opacity: .35; cursor: default; }
.zl-cv-btn-sep {
  width: 1px;
  height: 16px;
  background: var(--zl-cv-border);
  margin: 0 2px;
}

/* Recent Tabs strip */
.zl-cv-tabs {
  display: flex;
  align-items: center;
  gap: 2px;
  padding: 4px 10px 0;
  background: var(--zl-cv-surface);
  border-bottom: 1px solid var(--zl-cv-border);
  overflow-x: auto;
  scrollbar-width: thin;
  flex: none;
}
.zl-cv-tabs[hidden] { display: none; }
.zl-cv-tab {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 0 4px 0 0;
  border: 1px solid transparent;
  border-bottom: 2px solid transparent;
  border-radius: 6px 6px 0 0;
  background: transparent;
  color: var(--zl-cv-muted);
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 11.5px;
  white-space: nowrap;
  max-width: 190px;
}
.zl-cv-tab:hover { color: var(--zl-cv-text); background: var(--zl-cv-surface2); }
.zl-cv-tab.is-active {
  color: var(--zl-cv-text);
  background: var(--zl-cv-bg);
  border-color: var(--zl-cv-border);
  border-bottom-color: var(--frappe-lavender, #babbf1);
  font-weight: 600;
}
.zl-cv-tab-btn {
  display: inline-flex;
  align-items: center;
  padding: 4px 4px 5px 8px;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
  min-width: 0;
  overflow: hidden;
}
.zl-cv-tab-name { overflow: hidden; text-overflow: ellipsis; }
.zl-cv-tab-x {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 16px;
  height: 16px;
  border: 0;
  border-radius: 4px;
  background: transparent;
  color: inherit;
  opacity: .65;
  padding: 0;
  cursor: pointer;
  font-size: 13px;
  line-height: 1;
  flex: none;
}
.zl-cv-tab-x:hover { opacity: 1; background: rgba(231, 130, 132, .22); color: var(--frappe-red, #e78284); }

/* Context / Occurrence / Offline banners */
.zl-cv-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 12px;
  font-size: 12px;
  border-bottom: 1px solid var(--zl-cv-border);
  flex: none;
  flex-wrap: wrap;
}
.zl-cv-banner[hidden] { display: none; }
.zl-cv-banner.is-context {
  background: rgba(140, 170, 238, .12);
  color: var(--zl-cv-text);
}
.zl-cv-banner.is-offline {
  background: rgba(239, 159, 118, .14);
  color: var(--zl-cv-text);
}
.zl-cv-banner-msg {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  flex: 1;
}
.zl-cv-banner-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--frappe-blue, #8caaee);
  flex: none;
}
.zl-cv-banner.is-offline .zl-cv-banner-dot { background: var(--frappe-peach, #ef9f76); }
.zl-cv-banner-ctrls {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: none;
}
.zl-cv-occ-count {
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 11px;
  color: var(--zl-cv-muted);
  padding: 0 4px;
}

/* Sticky Find & Go-to-line bars */
.zl-cv-subbar {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  background: var(--zl-cv-surface2);
  border-bottom: 1px solid var(--zl-cv-border);
  flex: none;
}
.zl-cv-subbar[hidden] { display: none; }
.zl-cv-input {
  flex: 1;
  min-width: 100px;
  height: 28px;
  padding: 0 9px;
  border-radius: 6px;
  border: 1px solid var(--zl-cv-border2);
  background: var(--zl-cv-bg);
  color: var(--zl-cv-text);
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 12.5px;
}
.zl-cv-input::placeholder { color: var(--zl-cv-muted); }
.zl-cv-find-stat {
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 11.5px;
  color: var(--zl-cv-muted);
  min-width: 56px;
  text-align: right;
  white-space: nowrap;
}

/* Body: optional Outline sidebar + Code viewport */
.zl-cv-body {
  position: relative;
  flex: 1;
  min-height: 0;
  display: flex;
  overflow: hidden;
  background: var(--zl-cv-bg);
}
.zl-cv-outline {
  width: 224px;
  flex: none;
  display: flex;
  flex-direction: column;
  background: var(--zl-cv-surface);
  border-right: 1px solid var(--zl-cv-border);
  min-height: 0;
}
.zl-cv-outline[hidden] { display: none; }
.zl-cv-outline-hdr {
  padding: 6px 8px;
  border-bottom: 1px solid var(--zl-cv-border);
  display: flex;
  align-items: center;
  gap: 6px;
}
.zl-cv-outline-list {
  flex: 1;
  overflow-y: auto;
  padding: 4px;
  list-style: none;
  margin: 0;
}
.zl-cv-outline-item {
  width: 100%;
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 6px;
  padding: 5px 7px;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--zl-cv-text);
  font: inherit;
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}
.zl-cv-outline-item:hover { background: var(--zl-cv-surface2); }
.zl-cv-outline-name {
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  flex: 1;
}
.zl-cv-outline-meta {
  font-size: 10.5px;
  color: var(--zl-cv-muted);
  white-space: nowrap;
  flex: none;
}

/* Code scroll area */
.zl-cv-viewport {
  flex: 1;
  min-width: 0;
  overflow: auto;
  position: relative;
  background: var(--zl-cv-bg);
}
.zl-cv-load-bar {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 7px 12px;
  background: var(--zl-cv-surface);
  border-bottom: 1px solid var(--zl-cv-border);
  font-size: 12px;
  color: var(--zl-cv-muted);
}
.zl-cv-load-bar.is-bottom {
  border-bottom: 0;
  border-top: 1px solid var(--zl-cv-border);
}
.zl-cv-load-btn {
  padding: 4px 10px;
  border-radius: 6px;
  border: 1px solid var(--zl-cv-border2);
  background: var(--zl-cv-surface2);
  color: var(--zl-cv-text);
  font: inherit;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
}
.zl-cv-load-btn:hover { border-color: var(--frappe-lavender, #babbf1); }

/* Code lines table-like flex rows */
.zl-cv-lines {
  min-width: max-content;
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace);
  font-size: var(--zl-cv-fs, ${FONT_SIZE_DEFAULT}px);
  line-height: var(--zl-cv-lh, ${LINE_HEIGHT_PX}px);
  padding: 6px 0 18px;
}
.zl-cv-row {
  display: flex;
  align-items: stretch;
  height: var(--zl-cv-lh, ${LINE_HEIGHT_PX}px);
  padding-right: 18px;
  border-left: 3px solid transparent;
  position: relative;
}
.zl-cv-row:hover { background: rgba(198, 208, 245, .04); }
:root[data-theme="light"] .zl-cv-row:hover { background: rgba(30, 41, 59, .035); }
.zl-cv-row.is-occ {
  background: rgba(140, 170, 238, .09);
  border-left-color: rgba(140, 170, 238, .45);
}
.zl-cv-row.is-flow-write {
  background: rgba(166, 209, 137, .14);
  border-left-color: var(--frappe-green, #a6d189);
}
.zl-cv-row.is-flow-read {
  background: rgba(140, 170, 238, .13);
  border-left-color: var(--frappe-blue, #8caaee);
}
.zl-cv-row.is-flow-cond {
  background: rgba(129, 200, 190, .14);
  border-left-color: var(--frappe-teal, #81c8be);
}
.zl-cv-row.is-flow-pass {
  background: rgba(202, 158, 230, .14);
  border-left-color: var(--frappe-mauve, #ca9ee6);
}
:root[data-theme="light"] .zl-cv-row.is-flow-write {
  background: rgba(22, 163, 74, .10);
  border-left-color: #16a34a;
}
:root[data-theme="light"] .zl-cv-row.is-flow-read {
  background: rgba(37, 99, 235, .09);
  border-left-color: #2563eb;
}
:root[data-theme="light"] .zl-cv-row.is-flow-cond {
  background: rgba(15, 118, 110, .10);
  border-left-color: #0f766e;
}
:root[data-theme="light"] .zl-cv-row.is-flow-pass {
  background: rgba(124, 58, 237, .10);
  border-left-color: #7c3aed;
}
.zl-cv-row.is-hl {
  background: var(--zl-cv-hl-bg);
  border-left-color: var(--zl-cv-hl-border);
}
.zl-cv-row.is-selected {
  background: var(--zl-cv-sel-bg);
  border-left-color: var(--frappe-lavender, #babbf1);
}
.zl-cv-ln {
  flex: none;
  width: 56px;
  padding: 0 10px 0 6px;
  text-align: right;
  color: var(--zl-cv-ln);
  user-select: none;
  -webkit-user-select: none;
  cursor: pointer;
  border-right: 1px solid var(--zl-cv-border);
  background: transparent;
  border-top: 0;
  border-bottom: 0;
  border-left: 0;
  font: inherit;
  line-height: var(--zl-cv-lh, ${LINE_HEIGHT_PX}px);
}
.zl-cv-ln:hover { color: var(--zl-cv-text); }
.zl-cv-code {
  flex: 1;
  padding-left: 12px;
  white-space: pre;
  tab-size: 4;
}

/* Fixed-format COBOL column guides (cols 6 / 7 / 11 / 72 + dimmed seq & ID) */
.zl-cv-lines.has-col-guides .zl-cv-code {
  background-image:
    linear-gradient(to right,
      transparent calc(12px + 6ch - 1px), var(--zl-cv-guide) calc(12px + 6ch - 1px), var(--zl-cv-guide) calc(12px + 6ch), transparent calc(12px + 6ch),
      transparent calc(12px + 7ch - 1px), var(--zl-cv-guide) calc(12px + 7ch - 1px), var(--zl-cv-guide) calc(12px + 7ch), transparent calc(12px + 7ch),
      transparent calc(12px + 11ch - 1px), var(--zl-cv-guide) calc(12px + 11ch - 1px), var(--zl-cv-guide) calc(12px + 11ch), transparent calc(12px + 11ch),
      transparent calc(12px + 72ch - 1px), var(--zl-cv-guide-72) calc(12px + 72ch - 1px), var(--zl-cv-guide-72) calc(12px + 72ch), transparent calc(12px + 72ch)
    );
}
.zl-cv-lines.has-col-guides .zl-cv-seq,
.zl-cv-lines.has-col-guides .zl-cv-id {
  opacity: .48;
}

/* Cross-reference button inside code */
.zl-cv-xref {
  display: inline;
  padding: 0 2px;
  margin: 0;
  border: 0;
  border-radius: 3px;
  background: transparent;
  color: var(--frappe-blue, #8caaee);
  font: inherit;
  line-height: inherit;
  text-decoration: underline;
  text-decoration-style: dashed;
  text-underline-offset: 2px;
  cursor: pointer;
}
.zl-cv-xref:hover {
  background: rgba(140, 170, 238, .18);
  text-decoration-style: solid;
}

/* Find match highlights */
mark.zl-cv-mark {
  background: rgba(229, 200, 144, .34);
  color: inherit;
  border-radius: 2px;
  padding: 0;
}
mark.zl-cv-mark.is-cur {
  background: #ef9f76;
  color: #232634;
  font-weight: 600;
}
:root[data-theme="light"] mark.zl-cv-mark { background: rgba(234, 179, 8, .35); }
:root[data-theme="light"] mark.zl-cv-mark.is-cur { background: #d97706; color: #ffffff; }

/* Footer bar */
.zl-cv-ftr {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 12px;
  background: var(--zl-cv-surface);
  border-top: 1px solid var(--zl-cv-border);
  font-size: 11.5px;
  color: var(--zl-cv-muted);
  flex: none;
  flex-wrap: wrap;
}
.zl-cv-ftr-left, .zl-cv-ftr-right {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  max-width: 100%;
  min-width: 0;
}

/* Error & Offline summary views */
.zl-cv-state {
  padding: 20px;
  max-width: 720px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.zl-cv-card {
  padding: 14px 16px;
  border-radius: 10px;
  background: var(--zl-cv-surface);
  border: 1px solid var(--zl-cv-border);
}
.zl-cv-card h3 {
  margin: 0 0 6px;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--zl-cv-text);
}
.zl-cv-card p {
  margin: 0 0 8px;
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--zl-cv-muted);
}
.zl-cv-cmd {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border-radius: 7px;
  background: var(--zl-cv-bg);
  border: 1px solid var(--zl-cv-border2);
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 12px;
  color: var(--zl-cv-text);
  max-width: 100%;
  flex-wrap: wrap;
}
.zl-code-skeleton {
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.zl-code-skeleton-hdr {
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 11.5px;
  color: var(--zl-cv-muted);
  margin-bottom: 4px;
}
.zl-code-skeleton-row {
  display: flex;
  align-items: center;
  gap: 14px;
}
.zl-code-skeleton-ln {
  width: 32px;
  height: 11px;
  border-radius: 4px;
  flex-shrink: 0;
  background: var(--zl-cv-surface2, rgba(198, 208, 245, .09));
}
.zl-code-skeleton-bar {
  height: 12px;
  border-radius: 4px;
  background: linear-gradient(
    90deg,
    var(--zl-cv-surface, rgba(198, 208, 245, .08)) 25%,
    var(--zl-cv-surface2, rgba(198, 208, 245, .18)) 50%,
    var(--zl-cv-surface, rgba(198, 208, 245, .08)) 75%
  );
  background-size: 200% 100%;
  animation: zl-cv-shimmer 1.35s ease-in-out infinite;
}
@keyframes zl-cv-shimmer {
  0% { background-position: 200% 0; }
  100% { background-position: -200% 0; }
}
:root[data-theme="light"] .zl-code-skeleton-ln {
  background: rgba(15, 23, 42, .08);
}
:root[data-theme="light"] .zl-code-skeleton-bar {
  background: linear-gradient(
    90deg,
    rgba(15, 23, 42, .06) 25%,
    rgba(15, 23, 42, .14) 50%,
    rgba(15, 23, 42, .06) 75%
  );
  background-size: 200% 100%;
}
.zl-cv-meta-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
  gap: 8px;
}
.zl-cv-stat {
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--zl-cv-bg);
  border: 1px solid var(--zl-cv-border);
}
.zl-cv-stat b { display: block; font-size: 14px; color: var(--zl-cv-text); }
.zl-cv-stat span { font-size: 11px; color: var(--zl-cv-muted); }
.zl-cv-meta-list {
  list-style: none;
  margin: 6px 0 0;
  padding: 0;
  display: grid;
  gap: 4px;
}
.zl-cv-meta-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 8px;
  border-radius: 6px;
  background: var(--zl-cv-bg);
  font-size: 12px;
}
.zl-cv-meta-link {
  border: 0;
  background: transparent;
  padding: 0;
  color: var(--frappe-blue, #8caaee);
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 12px;
  cursor: pointer;
  text-align: left;
}
.zl-cv-meta-link:hover { text-decoration: underline; }

/* Word-wrap mode */
.zl-cv-lines.is-wrap { min-width: 0; width: 100%; }
.zl-cv-lines.is-wrap .zl-cv-row { height: auto; min-height: var(--zl-cv-lh, ${LINE_HEIGHT_PX}px); }
.zl-cv-lines.is-wrap .zl-cv-code { white-space: pre-wrap; overflow-wrap: anywhere; }

/* Regex find error feedback */
.zl-cv-input.is-invalid { border-color: var(--frappe-red, #e78284); }
.zl-cv-find-stat.is-err { color: var(--frappe-red, #e78284); }

/* Gutter annotations (Business Rules & Health Findings) — preserves fixed LINE_HEIGHT_PX */
.zl-cv-ann-slot {
  flex: none;
  width: 20px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  user-select: none;
  -webkit-user-select: none;
}
.zl-cv-ann-btn {
  width: 14px;
  height: 14px;
  padding: 0;
  border: 0;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 9.5px;
  font-weight: 700;
  line-height: 1;
  cursor: pointer;
  color: #232634;
  background: var(--frappe-teal, #81c8be);
  transition: transform 110ms ease;
}
.zl-cv-ann-btn:hover { transform: scale(1.18); }
.zl-cv-ann-btn.is-rule-check { background: var(--frappe-blue, #8caaee); }
.zl-cv-ann-btn.is-rule-calc { background: var(--frappe-teal, #81c8be); }
.zl-cv-ann-btn.is-sev-high { background: var(--frappe-red, #e78284); }
.zl-cv-ann-btn.is-sev-medium { background: var(--frappe-peach, #ef9f76); }
.zl-cv-ann-btn.is-sev-low { background: var(--frappe-lavender, #babbf1); }
.zl-cv-ann-btn.zl-cv-ann-dyn.is-dyn { background: var(--frappe-yellow, #e5c890); color: #232634; }
:root[data-theme="light"] .zl-cv-ann-btn { color: #ffffff; }
:root[data-theme="light"] .zl-cv-ann-btn.is-rule-check { background: #2563eb; }
:root[data-theme="light"] .zl-cv-ann-btn.is-rule-calc { background: #0f766e; }
:root[data-theme="light"] .zl-cv-ann-btn.is-sev-high { background: #dc2626; }
:root[data-theme="light"] .zl-cv-ann-btn.is-sev-medium { background: #d97706; }
:root[data-theme="light"] .zl-cv-ann-btn.is-sev-low { background: #4f46e5; }
:root[data-theme="light"] .zl-cv-ann-btn.zl-cv-ann-dyn.is-dyn { background: #d97706; color: #ffffff; }

/* Floating anchored annotation card */
.zl-cv-ann-card {
  position: absolute;
  left: 64px;
  top: 16px;
  width: min(400px, calc(100% - 80px));
  max-height: 60%;
  overflow-y: auto;
  z-index: 15;
  background: var(--zl-cv-surface);
  color: var(--zl-cv-text);
  border: 1px solid var(--zl-cv-border2);
  border-radius: 10px;
  box-shadow: 0 10px 28px rgba(0, 0, 0, .42);
  padding: 10px 12px;
  font-size: 12.5px;
  line-height: 1.45;
}
.zl-cv-ann-card[hidden] { display: none; }
.zl-cv-ann-card-hdr {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
  padding-bottom: 6px;
  border-bottom: 1px solid var(--zl-cv-border);
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 11.5px;
  font-weight: 600;
}
.zl-cv-ann-entry {
  padding: 6px 8px;
  border-radius: 7px;
  background: var(--zl-cv-bg);
  border: 1px solid var(--zl-cv-border);
  margin-bottom: 6px;
}
.zl-cv-ann-entry.is-dyn { border-color: rgba(229, 200, 144, .30); }
:root[data-theme="light"] .zl-cv-ann-entry.is-dyn { border-color: rgba(217, 119, 6, .30); }
.zl-cv-ann-entry:last-child { margin-bottom: 0; }
.zl-cv-ann-entry-top {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin-bottom: 3px;
}
.zl-cv-ann-tag {
  font-size: 10px;
  font-weight: 700;
  padding: 1px 5px;
  border-radius: 4px;
  text-transform: uppercase;
  background: var(--zl-cv-surface2);
  color: var(--zl-cv-text);
}
.zl-cv-ann-tag.is-rule { color: var(--frappe-teal, #81c8be); }
.zl-cv-ann-tag.is-sev-high { color: var(--frappe-red, #e78284); }
.zl-cv-ann-tag.is-sev-medium { color: var(--frappe-peach, #ef9f76); }
.zl-cv-ann-tag.is-sev-low { color: var(--frappe-lavender, #babbf1); }
.zl-cv-ann-tag.is-dyn { color: var(--frappe-yellow, #e5c890); background: rgba(229, 200, 144, .14); }
:root[data-theme="light"] .zl-cv-ann-tag.is-dyn { color: #b45309; background: rgba(217, 119, 6, .12); }
.zl-cv-ann-meta { font-size: 11px; color: var(--zl-cv-muted); font-family: var(--mono, monospace); }
.zl-cv-ann-body { color: var(--zl-cv-text); }
.zl-cv-ann-detail { color: var(--zl-cv-muted); font-size: 11.5px; margin-top: 3px; }

/* Outline | Relations side-strip tabs */
.zl-cv-side-tabs {
  display: flex;
  border-bottom: 1px solid var(--zl-cv-border);
  background: var(--zl-cv-surface2);
  flex: none;
}
.zl-cv-side-tab {
  flex: 1;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  padding: 7px 6px;
  border: 0;
  border-bottom: 2px solid transparent;
  background: transparent;
  color: var(--zl-cv-muted);
  font: inherit;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
}
.zl-cv-side-tab:hover { color: var(--zl-cv-text); }
.zl-cv-side-tab.is-active {
  color: var(--zl-cv-text);
  background: var(--zl-cv-surface);
  border-bottom-color: var(--frappe-lavender, #babbf1);
}
.zl-cv-side-cnt {
  font-family: var(--mono, monospace);
  font-size: 10.5px;
  opacity: .75;
}
.zl-cv-rel-sec {
  padding: 6px 6px 2px;
  font-size: 10.5px;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: .04em;
  color: var(--zl-cv-muted);
}
.zl-cv-rel-row {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 5px 7px;
  border-radius: 5px;
}
.zl-cv-rel-row:hover { background: var(--zl-cv-surface2); }
.zl-cv-rel-top {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 6px;
}
.zl-cv-rel-link {
  border: 0;
  background: transparent;
  padding: 0;
  color: var(--frappe-blue, #8caaee);
  font-family: var(--mono, monospace);
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
  text-align: left;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.zl-cv-rel-link:hover { text-decoration: underline; }
.zl-cv-rel-static {
  font-family: var(--mono, monospace);
  font-size: 11.5px;
  color: var(--zl-cv-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.zl-cv-rel-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 3px;
}
.zl-cv-rel-chip {
  border: 1px solid var(--zl-cv-border);
  border-radius: 4px;
  background: var(--zl-cv-bg);
  color: var(--zl-cv-muted);
  font-family: var(--mono, monospace);
  font-size: 10px;
  padding: 0 5px;
  line-height: 16px;
  cursor: pointer;
}
.zl-cv-rel-chip:hover { color: var(--zl-cv-text); border-color: var(--frappe-lavender, #babbf1); }

/* Quick File Switcher popover */
.zl-cv-switcher {
  position: absolute;
  top: 46px;
  left: 12px;
  right: 12px;
  max-width: 520px;
  z-index: 20;
  background: var(--zl-cv-surface);
  border: 1px solid var(--zl-cv-border2);
  border-radius: 10px;
  box-shadow: 0 12px 32px rgba(0, 0, 0, .48);
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.zl-cv-switcher[hidden] { display: none; }
.zl-cv-switcher-list {
  list-style: none;
  margin: 0;
  padding: 0;
  max-height: 280px;
  overflow-y: auto;
}
.zl-cv-sw-item {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 8px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--zl-cv-text);
  font: inherit;
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}
.zl-cv-sw-item:hover,
.zl-cv-sw-item.is-active { background: var(--zl-cv-surface2); }
.zl-cv-sw-main { min-width: 0; flex: 1; display: flex; flex-direction: column; gap: 1px; }
.zl-cv-sw-name { font-family: var(--mono, monospace); font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.zl-cv-sw-path { font-family: var(--mono, monospace); font-size: 10.5px; color: var(--zl-cv-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

/* Map Inspector panel top bar & subtle hooks */
.zl-cv-panel-bar {
  padding: 8px 16px 10px;
  border-bottom: 1px solid var(--hair, rgba(198, 208, 245, .10));
  display: flex;
  align-items: center;
  gap: 8px;
}
.zl-cv-panel-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  border-radius: 8px;
  border: 1px solid rgba(186, 187, 241, .35);
  background: rgba(186, 187, 241, .14);
  color: var(--frappe-lavender, #babbf1);
  font: inherit;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
}
.zl-cv-panel-btn svg { width: 14px; height: 14px; }
.zl-cv-panel-btn:hover { background: rgba(186, 187, 241, .24); }
:root[data-theme="light"] .zl-cv-panel-btn {
  border-color: rgba(36, 69, 130, .28);
  background: rgba(36, 69, 130, .09);
  color: #244582;
}
.zl-cv-panel-link {
  display: inline;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--frappe-blue, #8caaee);
  font-family: var(--mono, monospace);
  font-size: inherit;
  line-height: inherit;
  cursor: pointer;
  text-align: left;
  word-break: break-all;
}
.zl-cv-panel-link:hover { text-decoration: underline; }
:root[data-theme="light"] .zl-cv-panel-link { color: #244582; }
.zl-cv-mini-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  padding: 0;
  margin-left: 4px;
  border: 1px solid transparent;
  border-radius: 6px;
  background: transparent;
  color: var(--text-3, #949cbb);
  cursor: pointer;
  flex: none;
}
.zl-cv-mini-btn svg { width: 13px; height: 13px; }
.zl-cv-mini-btn:hover {
  color: var(--frappe-lavender, #babbf1);
  background: rgba(186, 187, 241, .14);
  border-color: rgba(186, 187, 241, .30);
}
.zl-cv-ref-code {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  padding: 0;
  margin-left: 2px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: inherit;
  opacity: .72;
  cursor: pointer;
  vertical-align: middle;
}
.zl-cv-ref-code svg { width: 11px; height: 11px; }
.zl-cv-ref-code:hover { opacity: 1; background: rgba(140, 170, 238, .22); }

/* Map view layout coordination when docked drawer is open */
@media (min-width: 1280px) {
  body:not(.zl-shell-active).zl-cv-open-right #panel {
    right: calc(var(--zl-cv-cur-w, 0px) + 16px);
  }
  body:not(.zl-shell-active).zl-cv-open-right #panel-resize {
    right: calc(var(--zl-cv-cur-w, 0px) + var(--panel-w, 360px) + 10px);
  }
  body:not(.zl-shell-active).zl-cv-open-right #zoom,
  body:not(.zl-shell-active).zl-cv-open-right #stage > #zoom {
    right: calc(var(--zl-cv-cur-w, 0px) + var(--pw, 0px) + 16px) !important;
  }
}
@media (min-width: 769px) {
  body:not(.zl-shell-active).zl-cv-open-bottom #panel {
    bottom: calc(var(--zl-cv-cur-h, 0px) + 16px);
  }
  body:not(.zl-shell-active).zl-cv-open-bottom #panel-resize {
    bottom: calc(var(--zl-cv-cur-h, 0px) + 32px);
  }
  body:not(.zl-shell-active).zl-cv-open-bottom #ask {
    bottom: calc(var(--zl-cv-cur-h, 0px) + 20px);
  }
  body:not(.zl-shell-active).zl-cv-open-bottom #ask-sheet {
    max-height: min(40vh, calc(100vh - var(--zl-cv-cur-h, 0px) - 140px));
  }
  body:not(.zl-shell-active):not(.zl-has-sidebar).zl-cv-open-bottom #zoom {
    bottom: calc(var(--zl-cv-cur-h, 0px) + 16px);
  }
}

/* Font-size zoom group (A- / A+) */
.zl-cv-zoom-grp {
  display: inline-flex;
  align-items: center;
  border: 1px solid var(--zl-cv-border);
  border-radius: 6px;
  overflow: hidden;
  background: var(--zl-cv-bg);
}
.zl-cv-zoom-btn {
  min-width: 26px;
  height: 26px;
  padding: 0 5px;
  border: 0;
  border-radius: 0;
  font-size: 11px;
  font-weight: 600;
}
.zl-cv-zoom-btn + .zl-cv-zoom-btn {
  border-left: 1px solid var(--zl-cv-border);
}

/* Dual-pane / Split View */
#zl-code-drawer.is-dock-right.has-split {
  width: var(--zl-cv-w, min(1080px, 84vw));
}
.zl-cv-panes {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: row;
  overflow: hidden;
}
.zl-cv-pane {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  position: relative;
}
.zl-cv-pane.is-secondary {
  border-left: 1px solid var(--zl-cv-border2);
  background: var(--zl-cv-bg);
}
.zl-cv-pane.is-secondary[hidden] { display: none; }
.zl-cv-split-hdr {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 5px 8px;
  background: var(--zl-cv-surface);
  border-bottom: 1px solid var(--zl-cv-border);
  flex: none;
  min-height: 36px;
}
.zl-cv-split-crumb { flex: 1; min-width: 0; font-size: 12px; }
.zl-cv-split-acts { display: inline-flex; align-items: center; gap: 2px; flex: none; }
.zl-cv-split-picker {
  padding: 8px;
  background: var(--zl-cv-surface);
  border-bottom: 1px solid var(--zl-cv-border);
  display: flex;
  flex-direction: column;
  gap: 6px;
  flex: none;
  max-height: 290px;
}
.zl-cv-split-picker[hidden] { display: none; }
.zl-cv-split-viewport { flex: 1; min-height: 0; }
.zl-cv-rel-split {
  border: 0;
  background: transparent;
  color: var(--zl-cv-muted);
  padding: 2px;
  border-radius: 4px;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  flex: none;
}
.zl-cv-rel-split svg { width: 12px; height: 12px; }
.zl-cv-rel-split:hover { color: var(--zl-cv-text); background: var(--zl-cv-surface2); }

/* Inline row chips (COPY Peek, Paragraph Lenses, JCL/COBOL Bindings, Mock pill) */
.zl-cv-inline-chips {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  margin-left: 10px;
  vertical-align: middle;
  white-space: normal;
  user-select: none;
  -webkit-user-select: none;
  font-family: var(--font, Inter, system-ui, -apple-system, sans-serif);
}
.zl-cv-chip {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  height: 17px;
  padding: 0 6px;
  border-radius: 4px;
  border: 1px solid var(--zl-cv-border2);
  background: var(--zl-cv-surface2);
  color: var(--zl-cv-muted);
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 10.5px;
  line-height: 15px;
  cursor: pointer;
  vertical-align: middle;
  white-space: nowrap;
}
.zl-cv-chip:hover { color: var(--zl-cv-text); border-color: var(--frappe-lavender, #babbf1); }
.zl-cv-chip.is-active {
  background: rgba(186, 187, 241, .18);
  color: var(--frappe-lavender, #babbf1);
  border-color: rgba(186, 187, 241, .42);
}
.zl-cv-chip.is-peek { color: var(--frappe-mauve, #ca9ee6); border-color: rgba(202, 158, 230, .35); }
.zl-cv-chip.is-lens { color: var(--frappe-teal, #81c8be); border-color: rgba(129, 200, 190, .32); }
.zl-cv-chip.is-lens.is-zero { color: var(--zl-cv-muted); border-color: var(--zl-cv-border); }
.zl-cv-chip.is-bind { color: var(--frappe-blue, #8caaee); border-color: rgba(140, 170, 238, .35); }
.zl-cv-chip.is-mock { color: var(--frappe-peach, #ef9f76); border-color: rgba(239, 159, 118, .35); }
:root[data-theme="light"] .zl-cv-chip.is-peek { color: #7c3aed; border-color: rgba(124, 58, 237, .28); }
:root[data-theme="light"] .zl-cv-chip.is-lens { color: #0f766e; border-color: rgba(15, 118, 110, .28); }
:root[data-theme="light"] .zl-cv-chip.is-bind { color: #244582; border-color: rgba(36, 69, 130, .28); }
:root[data-theme="light"] .zl-cv-chip.is-mock { color: #b45309; border-color: rgba(180, 83, 9, .28); }

/* Inline COPY / INCLUDE Peek card */
.zl-cv-peek {
  margin: 4px 18px 8px 60px;
  border: 1px solid var(--zl-cv-border2);
  border-left: 3px solid var(--frappe-mauve, #ca9ee6);
  border-radius: 8px;
  background: var(--zl-cv-surface);
  overflow: hidden;
  font-family: var(--font, Inter, system-ui, -apple-system, sans-serif);
}
.zl-cv-peek-hdr {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 10px;
  background: var(--zl-cv-surface2);
  border-bottom: 1px solid var(--zl-cv-border);
  font-size: 11.5px;
  flex-wrap: wrap;
}
.zl-cv-peek-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  color: var(--zl-cv-text);
  font-weight: 600;
}
.zl-cv-peek-sub { color: var(--zl-cv-muted); font-weight: 400; }
.zl-cv-peek-rep {
  padding: 1px 6px;
  border-radius: 4px;
  background: rgba(239, 159, 118, .16);
  color: var(--frappe-peach, #ef9f76);
  font-size: 10.5px;
  font-weight: 600;
}
:root[data-theme="light"] .zl-cv-peek-rep { color: #b45309; background: rgba(180, 83, 9, .10); }
.zl-cv-peek-acts { display: inline-flex; align-items: center; gap: 4px; flex: none; }
.zl-cv-peek-body {
  max-height: 240px;
  overflow: auto;
  background: var(--zl-cv-bg);
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: var(--zl-cv-fs, ${FONT_SIZE_DEFAULT}px);
  line-height: var(--zl-cv-lh, ${LINE_HEIGHT_PX}px);
  padding: 4px 0;
}
.zl-cv-peek-msg {
  padding: 10px 12px;
  font-family: var(--font, Inter, system-ui, -apple-system, sans-serif);
  font-size: 12px;
  color: var(--zl-cv-muted);
}

/* Floating anchored popover (Paragraph Callers / Multi-JCL Bindings) */
.zl-cv-popover {
  position: absolute;
  left: 72px;
  top: 24px;
  width: min(380px, calc(100% - 88px));
  max-height: 58%;
  overflow-y: auto;
  z-index: 16;
  background: var(--zl-cv-surface);
  color: var(--zl-cv-text);
  border: 1px solid var(--zl-cv-border2);
  border-radius: 10px;
  box-shadow: 0 10px 28px rgba(0, 0, 0, .44);
  padding: 8px 10px;
  font-size: 12px;
}
.zl-cv-popover[hidden] { display: none; }
.zl-cv-pop-hdr {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-bottom: 6px;
  margin-bottom: 6px;
  border-bottom: 1px solid var(--zl-cv-border);
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 11.5px;
  font-weight: 600;
}
.zl-cv-pop-list { list-style: none; margin: 0; padding: 0; display: grid; gap: 3px; }
.zl-cv-pop-item {
  width: 100%;
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 8px;
  border: 0;
  border-radius: 6px;
  background: var(--zl-cv-bg);
  color: var(--zl-cv-text);
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 11.5px;
  text-align: left;
  cursor: pointer;
}
.zl-cv-pop-item:hover { background: var(--zl-cv-surface2); }
.zl-cv-pop-meta { color: var(--zl-cv-muted); font-size: 10.5px; white-space: nowrap; }
.zl-cv-pop-empty { padding: 6px 4px; color: var(--zl-cv-muted); font-size: 12px; }

/* Git Diff Gutter (3px bars) & Inline Removed (-) Lines */
.zl-cv-git-bar {
  flex: none;
  width: 3px;
  position: relative;
  background: transparent;
}
.zl-cv-row.is-git-added .zl-cv-git-bar { background: var(--frappe-green, #a6d189); }
.zl-cv-row.is-git-modified .zl-cv-git-bar { background: var(--frappe-blue, #8caaee); }
.zl-cv-row.is-git-deleted-before .zl-cv-git-bar::before {
  content: '';
  position: absolute;
  left: 0;
  top: 0;
  width: 7px;
  height: 3px;
  background: var(--frappe-red, #e78284);
  border-radius: 0 2px 2px 0;
}
.zl-cv-row.is-git-deleted-after .zl-cv-git-bar::after {
  content: '';
  position: absolute;
  left: 0;
  bottom: -1px;
  width: 7px;
  height: 3px;
  background: var(--frappe-red, #e78284);
  border-radius: 0 2px 2px 0;
}
.zl-cv-lines.is-diff-open .zl-cv-row.is-git-added { background: rgba(166, 209, 137, .10); }
.zl-cv-lines.is-diff-open .zl-cv-row.is-git-modified { background: rgba(140, 170, 238, .10); }
.zl-cv-diff-del-block {
  border-top: 1px dashed rgba(231, 130, 132, .32);
  border-bottom: 1px dashed rgba(231, 130, 132, .32);
  background: rgba(231, 130, 132, .12);
}
.zl-cv-diff-del-row {
  display: flex;
  align-items: stretch;
  min-height: var(--zl-cv-lh, ${LINE_HEIGHT_PX}px);
  padding-right: 18px;
  border-left: 3px solid transparent;
  color: var(--zl-cv-text);
  opacity: .88;
}
.zl-cv-git-bar.is-del { background: var(--frappe-red, #e78284); }
.zl-cv-diff-ln { color: var(--frappe-red, #e78284); cursor: default; }
.zl-cv-badge.is-pill.is-git-diff {
  color: var(--frappe-green, #a6d189);
  border-color: rgba(166, 209, 137, .38);
  background: rgba(166, 209, 137, .12);
}
.zl-cv-badge.is-pill.is-git-diff.is-active {
  background: rgba(166, 209, 137, .26);
  border-color: var(--frappe-green, #a6d189);
}
:root[data-theme="light"] .zl-cv-row.is-git-added .zl-cv-git-bar { background: #16a34a; }
:root[data-theme="light"] .zl-cv-row.is-git-modified .zl-cv-git-bar { background: #2563eb; }
:root[data-theme="light"] .zl-cv-row.is-git-deleted-before .zl-cv-git-bar::before,
:root[data-theme="light"] .zl-cv-row.is-git-deleted-after .zl-cv-git-bar::after,
:root[data-theme="light"] .zl-cv-git-bar.is-del { background: #dc2626; }
:root[data-theme="light"] .zl-cv-diff-del-block { background: rgba(220, 38, 38, .08); }
:root[data-theme="light"] .zl-cv-diff-ln { color: #dc2626; }
:root[data-theme="light"] .zl-cv-badge.is-pill.is-git-diff { color: #15803d; background: rgba(21, 128, 61, .10); border-color: rgba(21, 128, 61, .28); }

/* Footer labels & mobile More popover */
.zl-cv-ftr { position: relative; }
.zl-cv-lbl-short { display: none; }
.zl-cv-ftr-more-btn { display: none; }
.zl-cv-ftr-more-menu {
  position: absolute;
  right: 8px;
  bottom: calc(100% + 4px);
  min-width: 170px;
  z-index: 25;
  background: var(--zl-cv-surface);
  border: 1px solid var(--zl-cv-border2);
  border-radius: 8px;
  box-shadow: 0 8px 24px rgba(0, 0, 0, .45);
  padding: 4px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.zl-cv-ftr-more-menu[hidden] { display: none; }
.zl-cv-ftr-more-menu .zl-cv-btn {
  width: 100%;
  justify-content: flex-start;
  min-height: 32px;
  height: 32px;
  padding: 0 8px;
}

/* Visually hidden a11y live region */
.zl-cv-sr {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

/* Diagram -> Code live sync highlight (subtle lavender, never jerks scroll) */
.zl-cv-row.is-sync-match {
  background: rgba(186, 187, 241, .16);
  border-left-color: var(--frappe-lavender, #babbf1);
  box-shadow: inset 0 0 0 1px rgba(186, 187, 241, .28);
}
:root[data-theme="light"] .zl-cv-row.is-sync-match {
  background: rgba(99, 102, 241, .11);
  border-left-color: #6366f1;
  box-shadow: inset 0 0 0 1px rgba(99, 102, 241, .22);
}

/* Split pane anchor label badge */
.zl-cv-split-badge {
  flex: none;
  max-width: 44%;
  overflow: hidden;
  text-overflow: ellipsis;
  color: var(--frappe-lavender, #babbf1);
  border-color: rgba(186, 187, 241, .34);
  background: rgba(186, 187, 241, .12);
}
:root[data-theme="light"] .zl-cv-split-badge {
  color: #4f46e5;
  border-color: rgba(79, 70, 229, .26);
  background: rgba(79, 70, 229, .09);
}

/* Clickable Navigation Trail (single-line multi-hop breadcrumb) */
.zl-cv-trail {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 3px 12px;
  min-height: 26px;
  background: var(--zl-cv-surface);
  border-bottom: 1px solid var(--zl-cv-border);
  overflow-x: auto;
  scrollbar-width: thin;
  flex: none;
  white-space: nowrap;
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 11px;
}
.zl-cv-trail-hop {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 1px 6px;
  border: 1px solid transparent;
  border-radius: 5px;
  background: transparent;
  color: var(--zl-cv-muted);
  font: inherit;
  cursor: pointer;
  white-space: nowrap;
  flex: none;
}
.zl-cv-trail-hop:hover {
  color: var(--zl-cv-text);
  background: var(--zl-cv-surface2);
  border-color: var(--zl-cv-border);
}
.zl-cv-trail-hop.is-active {
  color: var(--zl-cv-text);
  background: rgba(186, 187, 241, .16);
  border-color: rgba(186, 187, 241, .36);
  font-weight: 600;
}
.zl-cv-trail-hop.is-forward { opacity: .58; }
.zl-cv-trail-hop.is-forward:hover { opacity: 1; }
.zl-cv-trail-ln { color: var(--zl-cv-ln); font-size: 10px; }
.zl-cv-trail-sep { color: var(--zl-cv-ln); user-select: none; flex: none; }
:root[data-theme="light"] .zl-cv-trail-hop.is-active {
  background: rgba(79, 70, 229, .10);
  border-color: rgba(79, 70, 229, .28);
  color: #1e293b;
}

/* Compact Ego / Neighborhood Strip (Inputs -> [Current] -> Outputs) */
.zl-cv-ego {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 12px;
  min-height: 34px;
  background: var(--zl-cv-bg);
  border-bottom: 1px solid var(--zl-cv-border);
  flex: none;
  flex-wrap: wrap;
  font-size: 11px;
  line-height: 1.2;
}
.zl-cv-ego-side {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
  min-width: 0;
}
.zl-cv-ego-lbl {
  font-size: 10px;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: .04em;
  color: var(--zl-cv-ln);
  flex: none;
  margin-right: 1px;
}
.zl-cv-ego-arrow {
  color: var(--zl-cv-ln);
  font-size: 11px;
  user-select: none;
  flex: none;
}
.zl-cv-ego-current {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 6px;
  background: rgba(140, 170, 238, .16);
  border: 1px solid rgba(140, 170, 238, .38);
  color: var(--frappe-blue, #8caaee);
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 11px;
  font-weight: 700;
  white-space: nowrap;
  flex: none;
}
:root[data-theme="light"] .zl-cv-ego-current {
  background: rgba(37, 99, 235, .10);
  border-color: rgba(37, 99, 235, .30);
  color: #1d4ed8;
}
.zl-cv-ego-chip {
  display: inline-flex;
  align-items: center;
  border-radius: 6px;
  border: 1px solid var(--zl-cv-border);
  background: var(--zl-cv-surface);
  overflow: hidden;
  max-width: 190px;
}
.zl-cv-ego-chip:hover { border-color: var(--frappe-lavender, #babbf1); }
.zl-cv-ego-chip.is-jcl { border-color: rgba(239, 159, 118, .34); }
.zl-cv-ego-chip.is-tran,
.zl-cv-ego-chip.is-screen { border-color: rgba(202, 158, 230, .34); }
.zl-cv-ego-chip.is-copy { border-color: rgba(129, 200, 190, .34); }
.zl-cv-ego-chip.is-data { border-color: rgba(166, 209, 137, .34); }
.zl-cv-ego-chip.is-dyn {
  border-color: rgba(229, 200, 144, .48);
  background: rgba(229, 200, 144, .10);
}
.zl-cv-ego-chip.is-dyn .zl-cv-ego-chip-btn,
.zl-cv-ego-chip.is-dyn .zl-cv-ego-chip-tag,
.zl-cv-ego-lbl.is-dyn { color: var(--frappe-yellow, #e5c890); }
.zl-cv-ego-more.is-dyn {
  border-color: rgba(229, 200, 144, .45);
  color: var(--frappe-yellow, #e5c890);
}
:root[data-theme="light"] .zl-cv-ego-chip.is-dyn {
  border-color: rgba(217, 119, 6, .40);
  background: rgba(217, 119, 6, .09);
}
:root[data-theme="light"] .zl-cv-ego-chip.is-dyn .zl-cv-ego-chip-btn,
:root[data-theme="light"] .zl-cv-ego-chip.is-dyn .zl-cv-ego-chip-tag,
:root[data-theme="light"] .zl-cv-ego-lbl.is-dyn,
:root[data-theme="light"] .zl-cv-ego-more.is-dyn { color: #b45309; }
.zl-cv-ego-chip-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 2px 6px;
  border: 0;
  background: transparent;
  color: var(--zl-cv-text);
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 11px;
  line-height: 1.3;
  cursor: pointer;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.zl-cv-ego-chip-btn:hover { background: var(--zl-cv-surface2); }
.zl-cv-ego-chip-tag {
  font-family: var(--font, Inter, system-ui, sans-serif);
  font-size: 9.5px;
  color: var(--zl-cv-muted);
  text-transform: uppercase;
  flex: none;
}
.zl-cv-ego-split {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 2px 5px;
  border: 0;
  border-left: 1px solid var(--zl-cv-border);
  background: transparent;
  color: var(--zl-cv-muted);
  font-size: 11px;
  line-height: 1.2;
  cursor: pointer;
  flex: none;
}
.zl-cv-ego-split:hover {
  background: rgba(186, 187, 241, .18);
  color: var(--frappe-lavender, #babbf1);
}
.zl-cv-ego-more {
  padding: 2px 6px;
  border-radius: 5px;
  border: 1px dashed var(--zl-cv-border2);
  background: transparent;
  color: var(--zl-cv-muted);
  font: inherit;
  font-size: 10.5px;
  cursor: pointer;
}
.zl-cv-ego-more:hover { color: var(--zl-cv-text); border-color: var(--frappe-lavender, #babbf1); }
.zl-cv-ego-empty { color: var(--zl-cv-ln); font-style: italic; font-size: 11px; }

/* Dual-Pane Contract Header Banner */
.zl-cv-contract-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 12px;
  min-height: 34px;
  background: rgba(186, 187, 241, .12);
  border-bottom: 1px solid rgba(186, 187, 241, .28);
  color: var(--zl-cv-text);
  font-size: 11.5px;
  flex: none;
  flex-wrap: wrap;
}
:root[data-theme="light"] .zl-cv-contract-bar {
  background: rgba(79, 70, 229, .08);
  border-bottom-color: rgba(79, 70, 229, .22);
}
.zl-cv-contract-main {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  flex: 1 1 auto;
  flex-wrap: wrap;
}
.zl-cv-contract-tag {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 1px 6px;
  border-radius: 5px;
  background: rgba(186, 187, 241, .20);
  color: var(--frappe-lavender, #babbf1);
  font-size: 10.5px;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: .03em;
  flex: none;
}
.zl-cv-contract-tag svg { width: 12px; height: 12px; }
:root[data-theme="light"] .zl-cv-contract-tag {
  background: rgba(79, 70, 229, .14);
  color: #4f46e5;
}
.zl-cv-contract-title {
  font-weight: 600;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.zl-cv-contract-anchors {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-family: var(--mono, 'JetBrains Mono', ui-monospace, monospace);
  font-size: 11px;
  flex: none;
}
.zl-cv-contract-anchor {
  padding: 1px 6px;
  border-radius: 5px;
  border: 1px solid var(--zl-cv-border2);
  background: var(--zl-cv-surface);
  color: var(--zl-cv-text);
  font: inherit;
  cursor: pointer;
}
.zl-cv-contract-anchor:hover { border-color: var(--frappe-lavender, #babbf1); }
.zl-cv-contract-link { color: var(--frappe-lavender, #babbf1); font-weight: 700; }
.zl-cv-contract-acts {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: none;
}
.zl-cv-contract-acts .zl-cv-btn {
  height: 24px;
  min-width: 24px;
  padding: 0 7px;
  font-size: 11px;
  border-color: var(--zl-cv-border);
  background: var(--zl-cv-surface);
}

/* Stack split panes vertically on narrow viewports (< 900px) */
@media (max-width: 900px) {
  .zl-cv-panes { flex-direction: column; }
  .zl-cv-pane.is-secondary {
    border-left: 0;
    border-top: 1px solid var(--zl-cv-border2);
  }
}

/* Wrap header into 2 neat rows when drawer is narrow (including default right-dock) */
@container (max-width: 860px) {
  .zl-cv-hdr {
    flex-wrap: wrap;
    gap: 6px 8px;
    padding: 8px 10px 6px 12px;
  }
  .zl-cv-nav { order: 1; }
  .zl-cv-title-wrap {
    order: 2;
    flex: 1 1 calc(100% - 76px);
    min-width: 0;
  }
  .zl-cv-actions {
    order: 3;
    width: 100%;
    justify-content: flex-end;
    flex-wrap: wrap;
    border-top: 1px solid var(--zl-cv-border);
    padding-top: 6px;
  }
}

/* Narrow / Mobile full-viewport modal */
@media (max-width: 768px) {
  #zl-code-drawer.is-dock-right,
  #zl-code-drawer.is-dock-bottom,
  #zl-code-drawer.is-fullscreen {
    inset: 0 !important;
    width: 100% !important;
    height: 100% !important;
    max-width: none !important;
    max-height: none !important;
    border: 0 !important;
    z-index: 1010 !important;
  }
  .zl-cv-hdr {
    flex-wrap: wrap;
    gap: 6px;
    padding: 8px 10px;
  }
  .zl-cv-nav { order: 1; }
  .zl-cv-title-wrap {
    order: 2;
    flex: 1 1 calc(100% - 96px);
    min-width: 0;
  }
  .zl-cv-actions {
    order: 3;
    width: 100%;
    justify-content: flex-end;
    flex-wrap: wrap;
    border-top: 1px solid var(--zl-cv-border);
    padding-top: 6px;
  }
  .zl-cv-resize { display: none !important; }
  .zl-cv-hdr .zl-cv-btn { min-width: 36px; min-height: 36px; }
  .zl-cv-dock-ctrl,
  .zl-cv-btn-sep,
  .zl-cv-btn-txt { display: none !important; }
  .zl-cv-outline {
    position: absolute;
    top: 0;
    left: 0;
    bottom: 0;
    width: min(260px, 82vw);
    z-index: 10;
    box-shadow: 6px 0 24px rgba(0, 0, 0, .42);
  }
  .zl-cv-peek { margin: 4px 8px 8px 12px; }
  /* Compact single-row mobile footer (zero horizontal overflow at 375px) */
  .zl-cv-ftr {
    min-height: 36px;
    padding: 4px 8px;
    gap: 4px;
    flex-wrap: nowrap;
    overflow: visible;
  }
  .zl-cv-ftr-left { display: none; }
  .zl-cv-ftr-right {
    width: 100%;
    flex-wrap: nowrap;
    justify-content: space-between;
    gap: 3px;
  }
  .zl-cv-ftr .zl-cv-btn {
    min-width: 0;
    min-height: 28px;
    height: 28px;
    padding: 0 6px;
    font-size: 11px;
    gap: 3px;
    flex: 1 1 auto;
  }
  .zl-cv-ftr .zl-cv-btn svg { width: 13px; height: 13px; }
  .zl-cv-lbl-full { display: none; }
  .zl-cv-lbl-short { display: inline; }
  .zl-cv-ftr-secondary { display: none !important; }
  .zl-cv-ftr-more-btn { display: inline-flex; flex: 0 0 auto; }
}

@media (prefers-reduced-motion: reduce) {
  #zl-code-backdrop,
  #zl-code-drawer,
  #zl-code-drawer * {
    transition-duration: 0.01ms !important;
    animation-duration: 0.01ms !important;
    animation-iteration-count: 1 !important;
  }
  .zl-code-skeleton,
  .zl-code-skeleton * {
    animation: none !important;
  }
  #zl-code-drawer.is-dock-right,
  #zl-code-drawer.is-dock-bottom,
  #zl-code-drawer.is-fullscreen {
    transform: none;
  }
}
`;
  document.head.appendChild(style);

  // ---------- LRU Cache with auto-invalidation ----------
  const MAX_CACHE = 20;
  const sourceCache = new Map();
  const peekCache = new Map();
  const splitCache = new Map();
  const annCache = new Map();
  const relCache = new Map();
  let cachedGraphSha = window.FLOORPLAN_SERVER?.graphSha || '';
  let cachedGraphRef = getGraph();

  function clearCache() {
    sourceCache.clear();
    peekCache.clear();
    splitCache.clear();
    annCache.clear();
    relCache.clear();
    cachedGraphSha = window.FLOORPLAN_SERVER?.graphSha || '';
    cachedGraphRef = getGraph();
    xrefIndexGraphRef = null;
  }

  function checkCacheValidity() {
    const sha = window.FLOORPLAN_SERVER?.graphSha || '';
    const g = getGraph();
    if (sha !== cachedGraphSha || g !== cachedGraphRef) {
      clearCache();
    }
  }

  function lruGet(map, key) {
    checkCacheValidity();
    if (!map.has(key)) return null;
    const entry = map.get(key);
    map.delete(key);
    map.set(key, entry);
    return entry;
  }

  function lruSet(map, key, data) {
    checkCacheValidity();
    if (map.has(key)) map.delete(key);
    map.set(key, data);
    if (map.size > MAX_CACHE) {
      const oldest = map.keys().next().value;
      if (oldest !== undefined) map.delete(oldest);
    }
  }

  function cacheGet(path) {
    return lruGet(sourceCache, path);
  }

  function cacheSet(path, data) {
    lruSet(sourceCache, path, data);
  }

  function peekCacheGet(key) {
    return lruGet(peekCache, key);
  }

  function peekCacheSet(key, data) {
    lruSet(peekCache, key, data);
  }

  function splitCacheGet(path) {
    return lruGet(splitCache, path);
  }

  function splitCacheSet(path, data) {
    lruSet(splitCache, path, data);
  }

  function copyText(text) {
    if (SC.copy) return Promise.resolve(SC.copy(text));
    if (typeof navigator !== 'undefined' && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      return Promise.resolve(navigator.clipboard.writeText(text)).then(() => true, () => false);
    }
    return Promise.resolve(false);
  }

  // ---------- Line Annotations (Business Rules + Health Findings) ----------
  const SEV_RANK = { high: 3, medium: 2, low: 1 };

  function isHealthIssueDismissed(issue, G) {
    if (!issue) return true;
    if (typeof SC.healthDismissed === 'function') {
      try { return Boolean(SC.healthDismissed(issue)); } catch {}
    }
    const dismissed = (G && G.health && Array.isArray(G.health.dismissed)) ? G.health.dismissed : [];
    return dismissed.some((d) => d && d.id === issue.id && (!d.severity || d.severity === issue.severity));
  }

  function healthDismissedSignature(G) {
    const issues = (G && G.health && Array.isArray(G.health.issues)) ? G.health.issues : [];
    if (!issues.length) return '';
    const ids = [];
    for (let i = 0; i < issues.length; i += 1) {
      const issue = issues[i];
      if (issue && isHealthIssueDismissed(issue, G)) {
        ids.push(String(issue.id || i));
      }
    }
    return ids.join(',');
  }

  function resolveMemberPath(memberName) {
    if (!memberName) return '';
    ensureFileIndex();
    const list = xrefByName.get(String(memberName).toUpperCase());
    if (!list || !list.length) return '';
    const cpy = list.find((f) => String(f.kind || '').toLowerCase() === 'copybook');
    return (cpy || list[0]).p || '';
  }

  const DYN_KIND_LABELS = {
    dynamic_call: 'DYNAMIC CALL',
    dynamic_cics: 'DYNAMIC CICS',
    dynamic_sql: 'DYNAMIC SQL',
    cics_queue: 'CICS QUEUE',
    mq: 'IBM MQ',
    jcl_cond: 'JCL COND/IF',
    jcl_symbolic: 'JCL SYMBOLIC',
    utility_control_card: 'UTILITY CONTROL CARD',
  };

  function formatDynKindLabel(kind) {
    const k = String(kind || '').trim().toLowerCase();
    return DYN_KIND_LABELS[k] || String(kind || 'RUNTIME').replace(/_/g, ' ').toUpperCase();
  }

  function formatDynamicEgoLabel(d) {
    const kind = String(d?.kind || '').trim().toLowerCase();
    const target = String(d?.target || '').trim();
    if (kind === 'dynamic_call') return target ? `CALL ${target}` : 'CALL (dynamic)';
    if (kind === 'dynamic_cics') return target ? `CICS ${target}` : 'CICS (dynamic)';
    if (kind === 'dynamic_sql') return target && target.toUpperCase() !== 'SQL' ? `SQL ${target}` : 'DYNAMIC SQL';
    if (kind === 'cics_queue') return target ? `QUEUE ${target}` : 'CICS QUEUE';
    if (kind === 'mq') return target || 'MQ';
    if (kind === 'jcl_cond') {
      if (!target) return 'COND=';
      return /^(?:COND\b|IF\b)/i.test(target) ? target : `COND= ${target}`;
    }
    if (kind === 'jcl_symbolic') return target || '&SYM';
    if (kind === 'utility_control_card') return target || 'UTILITY';
    return target || formatDynKindLabel(kind);
  }

  function buildLineAnnotations(path) {
    checkCacheValidity();
    const norm = normalizePath(path);
    if (!norm) {
      return { byLine: new Map(), ruleLines: [], issueLines: [], dynLines: [], ruleCount: 0, issueCount: 0, dynCount: 0, topSev: 'medium' };
    }
    const G = getGraph();
    const dismissSig = healthDismissedSignature(G);
    const rawDynamics = (normalizePath(state.path) === norm && state.analysis && Array.isArray(state.analysis.dynamics))
      ? state.analysis.dynamics
      : [];
    const dynSig = rawDynamics.length
      ? rawDynamics.map((d) => `${d?.line || 0}:${d?.kind || ''}:${d?.target || ''}:${d?.detail || ''}`).join('|')
      : '';
    const cacheSig = `${dismissSig}||${dynSig}`;
    const cachedAnn = annCache.get(norm);
    if (cachedAnn && cachedAnn.sig === cacheSig) return cachedAnn.result;
    ensureFileIndex();
    const byLine = new Map();
    const ensureEntry = (ln) => {
      if (!byLine.has(ln)) byLine.set(ln, { rules: [], issues: [], dynamics: [] });
      return byLine.get(ln);
    };

    // 1. Business rules from G.rules (direct program rules + copybook member rules)
    const seenRules = new Set();
    const rulesMap = G.rules || {};
    for (const [ownerRaw, rawEntry] of Object.entries(rulesMap)) {
      const ownerPath = normalizePath(ownerRaw);
      const list = Array.isArray(rawEntry) ? rawEntry : (rawEntry && Array.isArray(rawEntry.rules) ? rawEntry.rules : []);
      for (const r of list) {
        let text = '';
        let kind = '';
        let line = 0;
        let para = '';
        let member = '';
        if (Array.isArray(r)) {
          text = String(r[0] || '');
          kind = String(r[1] || 'validation');
          line = Math.floor(Number(r[2]) || 0);
          para = r[4] ? String(r[4]) : '';
          member = r[5] ? String(r[5]) : '';
        } else if (r && typeof r === 'object') {
          text = String(r.summary || r.rule || r.text || '');
          kind = String(r.kind || 'validation');
          line = Math.floor(Number(r.line) || 0);
          para = r.paragraph || r.para ? String(r.paragraph || r.para) : '';
          member = r.member || r.copybook ? String(r.member || r.copybook) : '';
        }
        if (!text || line < 1) continue;
        const targetPath = (member && resolveMemberPath(member)) || ownerPath;
        if (targetPath !== norm) continue;
        const dedupKey = `${line}|${text}`;
        if (seenRules.has(dedupKey)) continue;
        seenRules.add(dedupKey);
        ensureEntry(line).rules.push({
          text,
          kind: kind.toLowerCase(),
          line,
          para,
          fromProgram: ownerPath !== norm ? ownerPath : '',
        });
      }
    }

    // 2. Health findings from G.health.issues (excluding dismissed)
    let topSev = 'low';
    const seenIssues = new Set();
    const issues = (G.health && Array.isArray(G.health.issues)) ? G.health.issues : [];
    for (const issue of issues) {
      if (!issue || isHealthIssueDismissed(issue, G)) continue;
      const sev = SEV_RANK[issue.severity] ? issue.severity : 'medium';
      for (const loc of issue.locations || []) {
        if (!loc || normalizePath(loc.file) !== norm) continue;
        const ln = Math.max(1, Math.floor(Number(loc.line) || 1));
        const key = `${ln}|${issue.id || issue.title || ''}`;
        if (seenIssues.has(key)) continue;
        seenIssues.add(key);
        if ((SEV_RANK[sev] || 0) > (SEV_RANK[topSev] || 0)) topSev = sev;
        ensureEntry(ln).issues.push({
          id: issue.id || '',
          severity: sev,
          title: String(issue.title || issue.kind || 'Health finding'),
          detail: String(issue.detail || ''),
          kind: String(issue.kind || ''),
          line: ln,
        });
      }
    }

    // 3. Dynamic / runtime-only indirection boundaries from state.analysis.dynamics (COBOL & JCL)
    const seenDyn = new Set();
    for (const d of rawDynamics) {
      if (!d || typeof d !== 'object') continue;
      const ln = Math.floor(Number(d.line) || 0);
      const kind = String(d.kind || '').trim();
      const target = String(d.target || '').trim();
      const detail = String(d.detail || '').trim();
      if (ln < 1 || (!kind && !target && !detail)) continue;
      const key = `${ln}|${kind}|${target}`;
      if (seenDyn.has(key)) continue;
      seenDyn.add(key);
      ensureEntry(ln).dynamics.push({
        kind: kind || 'dynamic',
        target,
        line: ln,
        detail,
      });
    }

    const ruleLines = [];
    const issueLines = [];
    const dynLines = [];
    let ruleCount = 0;
    let issueCount = 0;
    let dynCount = 0;
    for (const [ln, entry] of [...byLine.entries()].sort((a, b) => a[0] - b[0])) {
      if (entry.rules.length) {
        ruleLines.push(ln);
        ruleCount += entry.rules.length;
      }
      if (entry.issues.length) {
        issueLines.push(ln);
        issueCount += entry.issues.length;
      }
      if (entry.dynamics.length) {
        dynLines.push(ln);
        dynCount += entry.dynamics.length;
      }
    }
    const result = { byLine, ruleLines, issueLines, dynLines, ruleCount, issueCount, dynCount, topSev };
    annCache.set(norm, { sig: cacheSig, result });
    return result;
  }

  // ---------- File Relations (Outline | Relations side strip) ----------
  function findDataLayoutPath(storeName, G) {
    const up = String(storeName || '').toUpperCase();
    if (!up) return '';
    for (const ds of G.datasets || []) {
      if (String(ds.name || '').toUpperCase() === up) {
        for (const lay of ds.layouts || []) {
          if (lay && lay.source && lay.source.path) return normalizePath(lay.source.path);
        }
      }
    }
    for (const dr of G.devres || []) {
      if (String(dr.name || '').toUpperCase() === up) {
        const sp = (dr.schema && dr.schema.source) || dr.file || '';
        if (sp) return normalizePath(sp);
      }
    }
    return '';
  }

  function buildFileRelations(path) {
    checkCacheValidity();
    const norm = normalizePath(path);
    if (!norm) return { total: 0, sections: [] };
    if (relCache.has(norm)) return relCache.get(norm);
    ensureFileIndex();
    const G = getGraph();
    const fid = 'f:' + norm;
    const fMeta = filesByPath.get(norm);
    const fNameUp = String((fMeta && fMeta.name) || norm.split('/').pop() || '').toUpperCase();
    const code = (G.code && G.code[norm]) || {};
    const links = Array.isArray(G.links) ? G.links : [];
    const nodeById = new Map((G.nodes || []).map((n) => [n.id, n]));

    const calls = [];
    const callsSeen = new Set();
    for (const c of Array.isArray(code.calls) ? code.calls : []) {
      const name = String(Array.isArray(c) ? c[0] : (c.name || c.target || ''));
      const lines = Array.isArray(c) && Array.isArray(c[1]) ? c[1].map(Number).filter((n) => n > 0) : [];
      const target = normalizePath(Array.isArray(c) ? (c[2] || '') : (c.path || ''));
      const via = Array.isArray(c) ? String(c[3] || '') : '';
      if (!name) continue;
      const key = (target || name).toUpperCase();
      if (callsSeen.has(key)) continue;
      callsSeen.add(key);
      calls.push({ name, path: target, meta: via || '', lines });
    }

    const copies = [];
    const copiesSeen = new Set();
    for (const c of Array.isArray(code.copies) ? code.copies : []) {
      const name = String(Array.isArray(c) ? c[0] : (c.name || ''));
      const lines = Array.isArray(c) && Array.isArray(c[1]) ? c[1].map(Number).filter((n) => n > 0) : [];
      const target = normalizePath(Array.isArray(c) ? (c[2] || '') : (c.path || ''));
      if (!name) continue;
      const key = (target || name).toUpperCase();
      if (copiesSeen.has(key)) continue;
      copiesSeen.add(key);
      copies.push({ name, path: target, meta: '', lines });
    }

    const dataItems = [];
    const dataSeen = new Set();
    for (const d of Array.isArray(code.data) ? code.data : []) {
      const name = String(Array.isArray(d) ? d[0] : (d.name || ''));
      const kind = String(Array.isArray(d) ? (d[1] || '') : (d.kind || ''));
      const access = String(Array.isArray(d) ? (d[2] || '') : (d.access || ''));
      const lines = Array.isArray(d) && Array.isArray(d[3]) ? d[3].map(Number).filter((n) => n > 0) : [];
      if (!name) continue;
      const key = name.toUpperCase();
      if (dataSeen.has(key)) continue;
      dataSeen.add(key);
      dataItems.push({ name, path: findDataLayoutPath(name, G), meta: access || kind, lines });
    }

    const calledBy = [];
    const calledBySeen = new Set();
    const includedBy = [];
    const includedBySeen = new Set();

    // Reverse scan of G.code for exact caller/includer lines
    for (const [srcRaw, entry] of Object.entries(G.code || {})) {
      const srcPath = normalizePath(srcRaw);
      if (!srcPath || srcPath === norm || !entry) continue;
      const srcFile = filesByPath.get(srcPath);
      const srcName = (srcFile && srcFile.name) || srcPath.split('/').pop() || srcPath;
      for (const c of Array.isArray(entry.calls) ? entry.calls : []) {
        const tgt = normalizePath(Array.isArray(c) ? (c[2] || '') : (c.path || ''));
        if (tgt === norm && !calledBySeen.has(srcPath)) {
          calledBySeen.add(srcPath);
          const ln = Array.isArray(c) && Array.isArray(c[1]) && c[1][0] ? Number(c[1][0]) : 0;
          calledBy.push({ name: srcName, path: srcPath, targetLine: ln, meta: Array.isArray(c) ? String(c[3] || '') : '', lines: [] });
        }
      }
      for (const c of Array.isArray(entry.copies) ? entry.copies : []) {
        const tgt = normalizePath(Array.isArray(c) ? (c[2] || '') : (c.path || ''));
        if (tgt === norm && !includedBySeen.has(srcPath)) {
          includedBySeen.add(srcPath);
          const ln = Array.isArray(c) && Array.isArray(c[1]) && c[1][0] ? Number(c[1][0]) : 0;
          includedBy.push({ name: srcName, path: srcPath, targetLine: ln, meta: 'COPY', lines: [] });
        }
      }
    }

    // Supplement with G.links (covers JCL, PL/I, ASM, CSD, datasets not in G.code)
    for (const l of links) {
      if (!l) continue;
      if (l.a === fid && typeof l.b === 'string') {
        if (l.b.startsWith('f:')) {
          const tp = normalizePath(l.b.slice(2));
          const tf = filesByPath.get(tp);
          const tName = (tf && tf.name) || tp.split('/').pop() || tp;
          if (l.k === 'import') {
            if (!copiesSeen.has(tp.toUpperCase()) && !copiesSeen.has(tName.toUpperCase())) {
              copiesSeen.add(tp.toUpperCase());
              copies.push({ name: tName, path: tp, meta: '', lines: [] });
            }
          } else if (l.k === 'call' || l.k === 'exec') {
            if (!callsSeen.has(tp.toUpperCase()) && !callsSeen.has(tName.toUpperCase())) {
              callsSeen.add(tp.toUpperCase());
              calls.push({ name: tName, path: tp, meta: l.k, lines: [] });
            }
          }
        } else if (l.b.startsWith('n:dr.') || l.b.startsWith('n:ds.')) {
          const nd = nodeById.get(l.b.slice(2));
          const dName = (nd && nd.label) || l.b.slice(5);
          if (dName && !dataSeen.has(dName.toUpperCase())) {
            dataSeen.add(dName.toUpperCase());
            dataItems.push({ name: dName, path: findDataLayoutPath(dName, G), meta: l.k || 'data', lines: [] });
          }
        }
      } else if (l.b === fid && typeof l.a === 'string' && l.a.startsWith('f:')) {
        const sp = normalizePath(l.a.slice(2));
        if (!sp || sp === norm) continue;
        const sf = filesByPath.get(sp);
        const sName = (sf && sf.name) || sp.split('/').pop() || sp;
        if (l.k === 'import') {
          if (!includedBySeen.has(sp)) {
            includedBySeen.add(sp);
            includedBy.push({ name: sName, path: sp, meta: 'import', lines: [] });
          }
        } else if ((l.k === 'call' || l.k === 'exec') && !calledBySeen.has(sp)) {
          calledBySeen.add(sp);
          calledBy.push({ name: sName, path: sp, meta: l.k, lines: [] });
        }
      }
    }

    // Screens & Transactions (G.routes + G.screens)
    const screens = [];
    const screenSeen = new Set();
    for (const r of G.routes || []) {
      if (!r || normalizePath(r.f) !== norm) continue;
      const label = `${r.m || ''} ${r.p || ''}`.trim() || r.name || 'Transaction';
      const key = `r:${label}`;
      if (screenSeen.has(key)) continue;
      screenSeen.add(key);
      const ln = Number(r.l) || 0;
      screens.push({ name: label, path: '', meta: r.name && r.name !== label ? r.name : '', lines: ln > 0 ? [ln] : [] });
    }
    for (const s of G.screens || []) {
      if (!s) continue;
      const sp = normalizePath(s.file || '');
      const progMatch = (s.program && String(s.program).toUpperCase() === fNameUp)
        || (Array.isArray(s.programs) && s.programs.some((p) => String(p).toUpperCase() === fNameUp));
      if (sp !== norm && !progMatch) continue;
      const label = String(s.name || s.url || sp || 'Screen');
      const key = `s:${label}`;
      if (screenSeen.has(key)) continue;
      screenSeen.add(key);
      screens.push({ name: label, path: sp && sp !== norm ? sp : '', meta: (s.tags || [])[0] || 'Screen', lines: [] });
    }

    // Batch Jobs (G.flows + G.more_flows)
    const jobs = [];
    const jobsSeen = new Set();
    for (const fl of [...(G.flows || []), ...(G.more_flows || [])]) {
      if (!fl || !fl.id) continue;
      const aboutPath = normalizePath(fl.about || '');
      const stepMatch = (fl.steps || []).some((st) => st && st.ref === fid);
      if (aboutPath !== norm && !stepMatch) continue;
      const title = String(fl.title || fl.id);
      if (jobsSeen.has(title)) continue;
      jobsSeen.add(title);
      const firstFileStep = (fl.steps || []).find((st) => st && typeof st.ref === 'string' && st.ref.startsWith('f:'));
      const jobPath = aboutPath || (firstFileStep ? normalizePath(firstFileStep.ref.slice(2)) : '');
      jobs.push({
        name: title,
        path: jobPath && jobPath !== norm ? jobPath : '',
        meta: `${(fl.steps || []).length} steps`,
        lines: [],
      });
    }

    const sections = [
      { key: 'calls', title: 'Calls', items: calls },
      { key: 'calledBy', title: 'Called By', items: calledBy },
      { key: 'copies', title: 'Copybooks', items: copies },
      { key: 'includedBy', title: 'Included By', items: includedBy },
      { key: 'data', title: 'Data Accessed', items: dataItems },
      { key: 'screens', title: 'Screens & Transactions', items: screens },
      { key: 'jobs', title: 'Batch Jobs', items: jobs },
    ].filter((s) => s.items.length > 0);
    const total = sections.reduce((sum, s) => sum + s.items.length, 0);
    const res = { total, sections };
    relCache.set(norm, res);
    return res;
  }

  // ---------- State ----------
  const store = SC.store || { get: (_, d) => d, set: () => {} };
  const isMobile = () => window.matchMedia && window.matchMedia('(max-width: 768px)').matches;

  const egoStored = store.get('cv-ego', null);

  const state = {
    open: false,
    layout: store.get('cv-dock', 'right') === 'bottom' ? 'bottom' : 'right',
    prevDock: store.get('cv-dock', 'right') === 'bottom' ? 'bottom' : 'right',
    width: Number(store.get('cv-width', 0)) || 0,
    height: Number(store.get('cv-height', 0)) || 0,
    fontSize: clampFontSize(store.get('cv-fs', FONT_SIZE_DEFAULT)),
    colGuidesPref: store.get('cv-col-guides', null), // null = auto for fixed-format COBOL
    wrap: Boolean(store.get('cv-wrap', false)),
    egoPref: typeof egoStored === 'boolean' ? egoStored : null, // null = ON desktop (>768px), OFF mobile (<=768px)
    egoExpandIn: false,
    egoExpandOut: false,
    egoExpandDyn: false,
    outlineOpen: false,
    sideTab: 'outline', // 'outline' | 'relations'
    findOpen: false,
    gotoOpen: false,
    switcherOpen: false,
    switcherIdx: 0,
    switcherItems: [],
    annLine: 0,
    annRuleCycle: -1,
    annIssueCycle: -1,
    annDynCycle: -1,
    popoverOpen: false,
    moreMenuOpen: false,
    prevFocus: null,
    // Active file
    path: '',
    label: '',
    lang: 'TEXT',
    kind: '',
    encoding: '',
    etag: '',
    mtimeMs: 0,
    inMap: true,
    isFixedCobol: false,
    totalLines: 0,
    startLine: 1,
    endLine: 0,
    hasMore: false,
    truncated: false,
    lines: [],
    outline: [],
    analysis: null,
    peeks: new Map(), // lineNo -> peek state
    gitDiff: null,
    gitDiffOpen: false,
    offlineExcerpt: null,
    offlineSummary: false,
    error: null,
    loading: false,
    // Highlight & selection
    hlStart: 0,
    hlEnd: 0,
    occLines: [],
    occIdx: 0,
    selStart: 0,
    selEnd: 0,
    flowHighlights: new Map(), // lineNo -> 'write'|'read'|'cond'|'pass'
    context: '',
    query: '',
    assignDd: '',
    // Find state
    findQuery: '',
    findCase: false,
    findRegex: false,
    findError: '',
    findRemote: false,
    findRemoteTruncated: false,
    findMatches: [], // [{ lineNo, start, end }]
    findIdx: -1,
    // History, Tabs & Navigation Trail
    history: [],
    histIdx: -1,
    tabs: [], // [{ path, name, line }] max 6
    trail: [], // [{ path, name, line }] max 8
    trailIdx: -1,
    // Dual-pane Contract View metadata
    contract: {
      active: false,
      loading: false,
      kind: '',
      title: '',
      summary: '',
      target: '',
      leftPath: '',
      leftName: '',
      leftLine: 0,
      leftLabel: '',
      rightPath: '',
      rightName: '',
      rightLine: 0,
      rightLabel: '',
    },
    // Active Diagram -> Code sync highlight payload
    diagramSync: null,
    // Split secondary pane
    split: {
      open: false,
      pickerOpen: false,
      pickerItems: [],
      path: '',
      label: '',
      splitLabel: '',
      lang: 'TEXT',
      kind: '',
      isFixedCobol: false,
      lines: [],
      startLine: 1,
      endLine: 0,
      totalLines: 0,
      hlStart: 0,
      etag: '',
      offlineExcerpt: null,
      offlineSummary: false,
      loading: false,
      error: null,
      fetchCtrl: null,
    },
    // Async guards
    fetchCtrl: null,
    searchCtrl: null,
    gitCtrl: null,
    contractCtrl: null,
    renderGen: 0,
    chunkRaf: 0,
    hydratedRanges: [],
  };

  function isEgoVisible() {
    if (typeof state.egoPref === 'boolean') return state.egoPref;
    return !isMobile();
  }

  function getLineHeightPx() {
    return lineHeightFor(state.fontSize);
  }

  function getLocation() {
    if (typeof window !== 'undefined' && window.location) return window.location;
    if (typeof location !== 'undefined') return location;
    return null;
  }

  function getHistory() {
    if (typeof window !== 'undefined' && window.history) return window.history;
    if (typeof history !== 'undefined') return history;
    return null;
  }

  // ---------- DOM Construction ----------
  const backdrop = document.createElement('div');
  backdrop.id = 'zl-code-backdrop';
  backdrop.setAttribute('aria-hidden', 'true');
  document.body.appendChild(backdrop);

  const drawer = document.createElement('aside');
  drawer.id = 'zl-code-drawer';
  drawer.hidden = true;
  drawer.setAttribute('role', 'region');
  drawer.setAttribute('aria-label', 'Source code viewer');
  drawer.innerHTML = `
    <div class="zl-cv-resize" data-role="resize" title="Drag to resize · Double-click to reset"></div>
    <div class="zl-cv-hdr">
      <div class="zl-cv-nav">
        <button type="button" class="zl-cv-btn" data-act="back" title="Back (Alt+←)" aria-label="Previous file" disabled>${ICO.back}</button>
        <button type="button" class="zl-cv-btn" data-act="fwd" title="Forward (Alt+→)" aria-label="Next file" disabled>${ICO.fwd}</button>
      </div>
      <div class="zl-cv-title-wrap">
        <button type="button" class="zl-cv-crumb" data-role="crumb" data-act="switcher" title="Switch file (Ctrl+P)" aria-haspopup="listbox" aria-expanded="false"></button>
        <div class="zl-cv-badges" data-role="badges"></div>
      </div>
      <div class="zl-cv-actions">
        <button type="button" class="zl-cv-btn" data-act="mock-prog" title="Open COBOL unit-test mock setup for this program" aria-label="Mock program" hidden>${ICO.flask}<span class="zl-cv-btn-txt">Mock</span></button>
        <button type="button" class="zl-cv-btn" data-act="para-tree" title="Paragraph call tree" aria-label="Paragraph call tree" hidden>${ICO.paraTree}<span class="zl-cv-btn-txt">Tree</span></button>
        <button type="button" class="zl-cv-btn" data-act="data-flow" title="Trace field data flow" aria-label="Trace field data flow" hidden>${ICO.dataFlow}<span class="zl-cv-btn-txt">Data Flow</span></button>
        <button type="button" class="zl-cv-btn" data-act="sequence" title="Execution sequence diagram" aria-label="Execution sequence diagram" hidden>${ICO.sequence}<span class="zl-cv-btn-txt">Flow</span></button>
        <button type="button" class="zl-cv-btn" data-act="neighborhood" title="Toggle neighborhood strip" aria-label="Toggle neighborhood strip" aria-pressed="false">${ICO.ego}</button>
        <button type="button" class="zl-cv-btn" data-act="search-repo" title="Search workspace code (Ctrl+Shift+F)" aria-label="Search workspace code">${ICO.searchRepo}</button>
        <button type="button" class="zl-cv-btn" data-act="reload" title="Reload file from disk" aria-label="Reload file from disk" hidden>${ICO.reload}</button>
        <button type="button" class="zl-cv-btn" data-act="find" title="Find in file (Ctrl+F)" aria-label="Find in file" aria-pressed="false">${ICO.find}</button>
        <button type="button" class="zl-cv-btn" data-act="goto" title="Go to line (Ctrl+G)" aria-label="Go to line" aria-pressed="false">${ICO.gotoLine}</button>
        <button type="button" class="zl-cv-btn" data-act="outline" title="Toggle outline & relations" aria-label="Toggle outline and relations" aria-pressed="false">${ICO.outline}</button>
        <button type="button" class="zl-cv-btn" data-act="split" title="Toggle split view (Alt+S)" aria-label="Toggle split view" aria-pressed="false">${ICO.split}</button>
        <button type="button" class="zl-cv-btn" data-act="wrap" title="Toggle word wrap (Alt+Z)" aria-label="Toggle word wrap" aria-pressed="false">${ICO.wrap}</button>
        <button type="button" class="zl-cv-btn" data-act="cols" title="Toggle fixed-format column guides (6/7/11/72)" aria-label="Toggle column guides" aria-pressed="false">${ICO.cols}</button>
        <span class="zl-cv-zoom-grp" role="group" aria-label="Font size">
          <button type="button" class="zl-cv-btn zl-cv-zoom-btn" data-act="font-dec" title="Decrease font size" aria-label="Decrease font size">A-</button>
          <button type="button" class="zl-cv-btn zl-cv-zoom-btn" data-act="font-inc" title="Increase font size" aria-label="Increase font size">A+</button>
        </span>
        <span class="zl-cv-btn-sep" aria-hidden="true"></span>
        <button type="button" class="zl-cv-btn zl-cv-dock-ctrl" data-act="dock-right" title="Dock right" aria-label="Dock right">${ICO.dockRight}</button>
        <button type="button" class="zl-cv-btn zl-cv-dock-ctrl" data-act="dock-bottom" title="Dock bottom (wide view)" aria-label="Dock bottom">${ICO.dockBottom}</button>
        <button type="button" class="zl-cv-btn zl-cv-dock-ctrl" data-act="fullscreen" title="Toggle fullscreen" aria-label="Toggle fullscreen">${ICO.fullscreen}</button>
        <button type="button" class="zl-cv-btn" data-act="close" title="Close (Esc)" aria-label="Close code viewer">${ICO.close}</button>
      </div>
    </div>
    <div class="zl-cv-switcher" data-role="switcher" hidden>
      <input type="text" class="zl-cv-input" data-role="switcher-input" placeholder="Switch file (type name or path)…" aria-label="Quick file switcher" autocomplete="off" spellcheck="false">
      <ul class="zl-cv-switcher-list" data-role="switcher-list" role="listbox" aria-label="Matching files"></ul>
    </div>
    <div class="zl-cv-tabs" data-role="tabs" role="tablist" aria-label="Recent files" hidden></div>
    <nav class="zl-cv-trail" data-role="trail" aria-label="Navigation trail" hidden></nav>
    <div class="zl-cv-ego" data-role="ego" aria-label="Component neighborhood" hidden></div>
    <div class="zl-cv-contract-bar" data-role="contract-bar" hidden></div>
    <div class="zl-cv-banner is-context" data-role="ctx-banner" hidden>
      <div class="zl-cv-banner-msg"><span class="zl-cv-banner-dot" aria-hidden="true"></span><span data-role="ctx-text"></span></div>
      <div class="zl-cv-banner-ctrls" data-role="occ-ctrls" hidden>
        <span class="zl-cv-occ-count" data-role="occ-count"></span>
        <button type="button" class="zl-cv-btn" data-act="occ-prev" title="Previous occurrence" aria-label="Previous occurrence">${ICO.up}</button>
        <button type="button" class="zl-cv-btn" data-act="occ-next" title="Next occurrence" aria-label="Next occurrence">${ICO.down}</button>
      </div>
    </div>
    <div class="zl-cv-banner is-offline" data-role="offline-banner" hidden>
      <div class="zl-cv-banner-msg"><span class="zl-cv-banner-dot" aria-hidden="true"></span><span data-role="offline-text"></span></div>
      <div class="zl-cv-banner-ctrls">
        <button type="button" class="zl-cv-btn" data-act="copy-serve" title="Copy lu floorplan serve command">${ICO.copy}<span>Copy serve cmd</span></button>
      </div>
    </div>
    <div class="zl-cv-subbar" data-role="find-bar" hidden>
      <input type="text" class="zl-cv-input" data-role="find-input" placeholder="Find in file…" aria-label="Find in file" autocomplete="off" spellcheck="false">
      <span class="zl-cv-find-stat" data-role="find-stat"></span>
      <button type="button" class="zl-cv-btn" data-act="find-case" title="Match case" aria-label="Match case" aria-pressed="false">Aa</button>
      <button type="button" class="zl-cv-btn" data-act="find-regex" title="Use regular expression" aria-label="Use regular expression" aria-pressed="false">.*</button>
      <button type="button" class="zl-cv-btn" data-act="find-prev" title="Previous match (Shift+Enter)" aria-label="Previous match">${ICO.up}</button>
      <button type="button" class="zl-cv-btn" data-act="find-next" title="Next match (Enter)" aria-label="Next match">${ICO.down}</button>
      <button type="button" class="zl-cv-btn" data-act="find-close" title="Close find (Esc)" aria-label="Close find">${ICO.close}</button>
    </div>
    <div class="zl-cv-subbar" data-role="goto-bar" hidden>
      <input type="text" class="zl-cv-input" data-role="goto-input" placeholder="Go to line (e.g. 142 or 142-160)…" aria-label="Go to line number" autocomplete="off" spellcheck="false">
      <button type="button" class="zl-cv-btn" data-act="goto-go">Jump</button>
      <button type="button" class="zl-cv-btn" data-act="goto-close" title="Close (Esc)" aria-label="Close go to line">${ICO.close}</button>
    </div>
    <div class="zl-cv-body" data-role="body">
      <div class="zl-cv-outline" data-role="outline-pane" hidden>
        <div class="zl-cv-side-tabs" role="tablist" aria-label="Sidebar view">
          <button type="button" class="zl-cv-side-tab is-active" role="tab" aria-selected="true" data-side-tab="outline">Outline <span class="zl-cv-side-cnt" data-role="outline-cnt"></span></button>
          <button type="button" class="zl-cv-side-tab" role="tab" aria-selected="false" data-side-tab="relations">Relations <span class="zl-cv-side-cnt" data-role="relations-cnt"></span></button>
        </div>
        <div class="zl-cv-outline-hdr">
          <input type="text" class="zl-cv-input" data-role="outline-filter" placeholder="Filter symbols…" aria-label="Filter outline or relations" autocomplete="off" spellcheck="false">
        </div>
        <ul class="zl-cv-outline-list" data-role="outline-list"></ul>
      </div>
      <div class="zl-cv-panes" data-role="panes">
        <div class="zl-cv-pane is-primary">
          <div class="zl-cv-viewport" data-role="viewport" tabindex="0"></div>
        </div>
        <div class="zl-cv-pane is-secondary" data-role="split-pane" hidden>
          <div class="zl-cv-split-hdr">
            <button type="button" class="zl-cv-crumb zl-cv-split-crumb" data-act="split-pick" data-role="split-crumb" title="Choose file for split pane"></button>
            <span class="zl-cv-badge zl-cv-split-badge" data-role="split-badge" hidden></span>
            <div class="zl-cv-split-acts">
              <button type="button" class="zl-cv-btn" data-act="split-swap" title="Swap with primary pane" aria-label="Swap with primary pane">${ICO.swap}</button>
              <button type="button" class="zl-cv-btn" data-act="split-close" title="Close split pane" aria-label="Close split pane">${ICO.close}</button>
            </div>
          </div>
          <div class="zl-cv-split-picker" data-role="split-picker" hidden>
            <input type="text" class="zl-cv-input" data-role="split-picker-input" placeholder="Pick file for split pane…" aria-label="Filter split pane files" autocomplete="off" spellcheck="false">
            <ul class="zl-cv-switcher-list" data-role="split-picker-list" role="listbox" aria-label="Split pane file suggestions"></ul>
          </div>
          <div class="zl-cv-viewport zl-cv-split-viewport" data-role="split-viewport" tabindex="0"></div>
        </div>
      </div>
      <div class="zl-cv-ann-card" data-role="ann-card" role="dialog" aria-label="Line annotations" hidden></div>
      <div class="zl-cv-popover" data-role="popover" role="dialog" aria-label="Code references" hidden></div>
    </div>
    <div class="zl-cv-ftr">
      <div class="zl-cv-ftr-left" data-role="ftr-info"></div>
      <div class="zl-cv-ftr-right">
        <button type="button" class="zl-cv-btn" data-act="copy-code" title="Copy selected lines or loaded code">${ICO.copy}<span class="zl-cv-lbl-full" data-role="copy-code-lbl">Copy</span><span class="zl-cv-lbl-short">Copy</span></button>
        <button type="button" class="zl-cv-btn" data-act="copy-path" title="Copy file path or line citation">${ICO.copy}<span class="zl-cv-lbl-full" data-role="copy-path-lbl">Copy path</span><span class="zl-cv-lbl-short">Ref</span></button>
        <button type="button" class="zl-cv-btn" data-act="copy-link" title="Copy shareable deep link URL">${ICO.link}<span class="zl-cv-lbl-full" data-role="copy-link-lbl">Copy link</span><span class="zl-cv-lbl-short">Link</span></button>
        <button type="button" class="zl-cv-btn" data-act="ask" title="Ask about selected code or current file">${ICO.ask}<span class="zl-cv-lbl-full" data-role="ask-lbl">Ask</span><span class="zl-cv-lbl-short">Ask</span></button>
        <button type="button" class="zl-cv-btn zl-cv-ftr-secondary" data-act="download" title="Download full source file" aria-label="Download full source file" hidden>${ICO.download}<span>Download</span></button>
        <a class="zl-cv-btn zl-cv-ftr-secondary" data-role="ide-link" hidden>${ICO.external}<span>Open in IDE</span></a>
        <button type="button" class="zl-cv-btn zl-cv-ftr-more-btn" data-act="ftr-more" title="More actions" aria-label="More actions" aria-haspopup="menu" aria-expanded="false">${ICO.more}<span class="zl-cv-lbl-short">More</span></button>
      </div>
      <div class="zl-cv-ftr-more-menu" data-role="ftr-more-menu" role="menu" aria-label="More code actions" hidden>
        <button type="button" class="zl-cv-btn" role="menuitem" data-act="download">${ICO.download}<span>Download file</span></button>
        <a class="zl-cv-btn" role="menuitem" data-role="ide-link-more" hidden>${ICO.external}<span>Open in IDE</span></a>
        <button type="button" class="zl-cv-btn" role="menuitem" data-act="split">${ICO.split}<span>Toggle split view</span></button>
        <button type="button" class="zl-cv-btn" role="menuitem" data-act="font-dec"><span>A-</span><span>Smaller font</span></button>
        <button type="button" class="zl-cv-btn" role="menuitem" data-act="font-inc"><span>A+</span><span>Larger font</span></button>
      </div>
    </div>
    <div class="zl-cv-sr" role="status" aria-live="polite" data-role="live"></div>
  `;
  document.body.appendChild(drawer);

  const $r = (role) => drawer.querySelector(`[data-role="${role}"]`);
  const $a = (act) => drawer.querySelector(`[data-act="${act}"]`);
  const elResize = $r('resize');
  const elCrumb = $r('crumb');
  const elBadges = $r('badges');
  const elSwitcher = $r('switcher');
  const elSwitcherInput = $r('switcher-input');
  const elSwitcherList = $r('switcher-list');
  const elTabs = $r('tabs');
  const elTrail = $r('trail');
  const elEgo = $r('ego');
  const elContractBar = $r('contract-bar');
  const elCtxBanner = $r('ctx-banner');
  const elCtxText = $r('ctx-text');
  const elOccCtrls = $r('occ-ctrls');
  const elOccCount = $r('occ-count');
  const elOfflineBanner = $r('offline-banner');
  const elOfflineText = $r('offline-text');
  const elFindBar = $r('find-bar');
  const elFindInput = $r('find-input');
  const elFindStat = $r('find-stat');
  const elGotoBar = $r('goto-bar');
  const elGotoInput = $r('goto-input');
  const elBody = $r('body');
  const elOutlinePane = $r('outline-pane');
  const elOutlineCnt = $r('outline-cnt');
  const elRelationsCnt = $r('relations-cnt');
  const elOutlineFilter = $r('outline-filter');
  const elOutlineList = $r('outline-list');
  const elViewport = $r('viewport');
  const elSplitPane = $r('split-pane');
  const elSplitCrumb = $r('split-crumb');
  const elSplitBadge = $r('split-badge');
  const elSplitPicker = $r('split-picker');
  const elSplitPickerInput = $r('split-picker-input');
  const elSplitPickerList = $r('split-picker-list');
  const elSplitViewport = $r('split-viewport');
  const elAnnCard = $r('ann-card');
  const elPopover = $r('popover');
  const elFtrInfo = $r('ftr-info');
  const elCopyCodeLbl = $r('copy-code-lbl');
  const elCopyPathLbl = $r('copy-path-lbl');
  const elAskLbl = $r('ask-lbl');
  const elIdeLink = $r('ide-link');
  const elIdeLinkMore = $r('ide-link-more');
  const elMoreMenu = $r('ftr-more-menu');
  const elLive = $r('live');

  function applyFontSize() {
    const fs = clampFontSize(state.fontSize);
    state.fontSize = fs;
    const lh = lineHeightFor(fs);
    drawer.style.setProperty('--zl-cv-fs', `${fs}px`);
    drawer.style.setProperty('--zl-cv-lh', `${lh}px`);
    const decBtn = $a('font-dec');
    const incBtn = $a('font-inc');
    if (decBtn) {
      decBtn.disabled = fs <= FONT_SIZE_MIN;
      decBtn.title = `Decrease font size (${fs}px)`;
    }
    if (incBtn) {
      incBtn.disabled = fs >= FONT_SIZE_MAX;
      incBtn.title = `Increase font size (${fs}px)`;
    }
  }

  function setFontSize(nextFs) {
    const clamped = clampFontSize(nextFs);
    if (clamped === state.fontSize) {
      applyFontSize();
      return;
    }
    const prevLh = getLineHeightPx();
    const topLineOffset = prevLh > 0 ? Math.floor((elViewport.scrollTop || 0) / prevLh) : 0;
    state.fontSize = clamped;
    store.set('cv-fs', clamped);
    applyFontSize();
    if (state.open && state.lines.length) {
      const aboveSlot = elViewport.querySelector('[data-slot="above"]');
      const belowSlot = elViewport.querySelector('[data-slot="below"]');
      if (aboveSlot || belowSlot) {
        renderCodeViewport(state.startLine + topLineOffset);
      } else if (topLineOffset > 0) {
        elViewport.scrollTop = topLineOffset * getLineHeightPx();
      }
    }
    announce(`Font size ${clamped}px`);
  }
  applyFontSize();

  function getActiveLineRange() {
    if (state.selStart > 0) {
      const a = Math.min(state.selStart, state.selEnd || state.selStart);
      const b = Math.max(state.selStart, state.selEnd || state.selStart);
      return { line: a, end: b > a ? b : 0 };
    }
    if (state.hlStart > 0) {
      const a = state.hlStart;
      const b = state.hlEnd && state.hlEnd > a ? state.hlEnd : 0;
      return { line: a, end: b };
    }
    return { line: 0, end: 0 };
  }

  function getDeepLink() {
    const loc = getLocation();
    const curHash = loc ? (loc.hash || '') : '';
    const range = state.open && state.path ? getActiveLineRange() : { line: 0, end: 0 };
    const nextHash = state.open && state.path
      ? buildDeepLinkHash(curHash, state.path, range.line || 1, range.end)
      : buildDeepLinkHash(curHash, '', 0, 0);
    if (!loc) return nextHash;
    const base = loc.href
      ? String(loc.href).split('#')[0]
      : ((loc.origin || '') + (loc.pathname || '') + (loc.search || ''));
    return base + nextHash;
  }

  function syncUrlHash() {
    const loc = getLocation();
    const hist = getHistory();
    if (!loc) return;
    const curHash = loc.hash || '';
    const range = state.open && state.path ? getActiveLineRange() : { line: 0, end: 0 };
    const nextHash = state.open && state.path
      ? buildDeepLinkHash(curHash, state.path, range.line, range.end)
      : buildDeepLinkHash(curHash, '', 0, 0);
    if (nextHash === curHash) return;
    const nextUrl = nextHash || ((loc.pathname || '') + (loc.search || ''));
    if (hist && typeof hist.replaceState === 'function') {
      try {
        hist.replaceState(hist.state ?? null, '', nextUrl);
      } catch {}
    }
  }

  function announce(msg) {
    if (!elLive) return;
    elLive.textContent = '';
    requestAnimationFrame(() => { elLive.textContent = String(msg || ''); });
  }

  function isModalMode() {
    return state.layout === 'fullscreen' || isMobile();
  }

  function syncOverlayLayer() {
    const linOverlay = document.getElementById('zl-lin-overlay');
    const above = state.layout === 'fullscreen' || Boolean(linOverlay);
    drawer.classList.toggle('zl-cv-above-overlay', above);
  }

  // Watch document.body for #zl-lin-overlay add/remove so fullscreen Lineage never traps an open drawer
  if (typeof MutationObserver === 'function' && document.body) {
    const overlayObs = new MutationObserver((mutations) => {
      for (const m of mutations) {
        for (const n of m.addedNodes || []) {
          if (n && n.id === 'zl-lin-overlay') { syncOverlayLayer(); return; }
        }
        for (const n of m.removedNodes || []) {
          if (n && n.id === 'zl-lin-overlay') { syncOverlayLayer(); return; }
        }
      }
    });
    overlayObs.observe(document.body, { childList: true });
  }

  function syncShellLayout() {
    const rootStyle = document.documentElement && document.documentElement.style;
    const desktop = !isMobile();
    if (state.open && desktop && state.layout === 'right') {
      document.body.classList.add('zl-cv-open-right');
      document.body.classList.remove('zl-cv-open-bottom');
      const fallbackW = state.split.open
        ? Math.min(1080, Math.round((window.innerWidth || 1280) * 0.84))
        : Math.min(680, Math.round((window.innerWidth || 1280) * 0.54));
      const w = state.width >= 320
        ? state.width
        : (Math.round(drawer.getBoundingClientRect().width) || fallbackW);
      rootStyle?.setProperty('--zl-cv-cur-w', `${w}px`);
      rootStyle?.removeProperty('--zl-cv-cur-h');
    } else if (state.open && desktop && state.layout === 'bottom') {
      document.body.classList.add('zl-cv-open-bottom');
      document.body.classList.remove('zl-cv-open-right');
      const ht = state.height >= 200
        ? state.height
        : (Math.round(drawer.getBoundingClientRect().height) || Math.round((window.innerHeight || 800) * 0.45));
      rootStyle?.setProperty('--zl-cv-cur-h', `${ht}px`);
      rootStyle?.removeProperty('--zl-cv-cur-w');
    } else {
      document.body.classList.remove('zl-cv-open-right', 'zl-cv-open-bottom');
      rootStyle?.removeProperty('--zl-cv-cur-w');
      rootStyle?.removeProperty('--zl-cv-cur-h');
    }
  }

  function applyLayout() {
    drawer.classList.remove('is-dock-right', 'is-dock-bottom', 'is-fullscreen');
    drawer.classList.add(`is-${state.layout === 'fullscreen' ? 'fullscreen' : 'dock-' + state.layout}`);
    if (state.layout === 'right' && state.width >= 320) {
      drawer.style.setProperty('--zl-cv-w', `${state.width}px`);
    } else {
      drawer.style.removeProperty('--zl-cv-w');
    }
    if (state.layout === 'bottom' && state.height >= 200) {
      drawer.style.setProperty('--zl-cv-h', `${state.height}px`);
    } else {
      drawer.style.removeProperty('--zl-cv-h');
    }
    const modal = state.open && isModalMode();
    backdrop.classList.toggle('is-open', modal);
    if (modal) {
      drawer.setAttribute('role', 'dialog');
      drawer.setAttribute('aria-modal', 'true');
    } else {
      drawer.setAttribute('role', 'region');
      drawer.removeAttribute('aria-modal');
    }
    $a('dock-right')?.classList.toggle('is-active', state.layout === 'right');
    $a('dock-bottom')?.classList.toggle('is-active', state.layout === 'bottom');
    const fsBtn = $a('fullscreen');
    if (fsBtn) {
      fsBtn.classList.toggle('is-active', state.layout === 'fullscreen');
      fsBtn.innerHTML = state.layout === 'fullscreen' ? ICO.exitFs : ICO.fullscreen;
      fsBtn.title = state.layout === 'fullscreen' ? 'Exit fullscreen (Esc)' : 'Fullscreen';
    }
    syncOverlayLayer();
    syncShellLayout();
    renderEgoStrip();
  }

  function colGuidesActive() {
    if (state.colGuidesPref !== null) return Boolean(state.colGuidesPref);
    return state.lang === 'COBOL' && state.isFixedCobol;
  }

  function syncColGuidesBtn() {
    const active = colGuidesActive();
    const btn = $a('cols');
    if (btn) btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    const linesEl = elViewport.querySelector('.zl-cv-lines');
    if (linesEl) linesEl.classList.toggle('has-col-guides', active);
  }

  function syncWrapBtn() {
    const btn = $a('wrap');
    if (btn) btn.setAttribute('aria-pressed', state.wrap ? 'true' : 'false');
    const linesEl = elViewport.querySelector('.zl-cv-lines');
    if (linesEl) linesEl.classList.toggle('is-wrap', state.wrap);
  }

  // ---------- Drag Resizing (pointer capture, clamped, dblclick reset) ----------
  let dragInfo = null;
  elResize.addEventListener('pointerdown', (e) => {
    if (state.layout === 'fullscreen' || isMobile()) return;
    e.preventDefault();
    elResize.setPointerCapture(e.pointerId);
    elResize.classList.add('is-dragging');
    const rect = drawer.getBoundingClientRect();
    dragInfo = {
      id: e.pointerId,
      axis: state.layout === 'right' ? 'x' : 'y',
      startX: e.clientX,
      startY: e.clientY,
      startW: rect.width,
      startH: rect.height,
    };
  });
  elResize.addEventListener('pointermove', (e) => {
    if (!dragInfo || e.pointerId !== dragInfo.id) return;
    if (dragInfo.axis === 'x') {
      const maxW = Math.min(1280, Math.floor(window.innerWidth * 0.90));
      const nextW = Math.max(340, Math.min(maxW, Math.round(dragInfo.startW + (dragInfo.startX - e.clientX))));
      state.width = nextW;
      drawer.style.setProperty('--zl-cv-w', `${nextW}px`);
    } else {
      const maxH = Math.floor(window.innerHeight * 0.84);
      const nextH = Math.max(200, Math.min(maxH, Math.round(dragInfo.startH + (dragInfo.startY - e.clientY))));
      state.height = nextH;
      drawer.style.setProperty('--zl-cv-h', `${nextH}px`);
    }
    syncShellLayout();
  });
  const endResize = (e) => {
    if (!dragInfo || e.pointerId !== dragInfo.id) return;
    elResize.classList.remove('is-dragging');
    try { elResize.releasePointerCapture(e.pointerId); } catch {}
    if (dragInfo.axis === 'x' && state.width) store.set('cv-width', state.width);
    if (dragInfo.axis === 'y' && state.height) store.set('cv-height', state.height);
    dragInfo = null;
    syncShellLayout();
  };
  elResize.addEventListener('pointerup', endResize);
  elResize.addEventListener('pointercancel', endResize);
  elResize.addEventListener('dblclick', () => {
    if (state.layout === 'right') {
      state.width = 0;
      store.set('cv-width', 0);
    } else if (state.layout === 'bottom') {
      state.height = 0;
      store.set('cv-height', 0);
    }
    applyLayout();
  });

  // ---------- Tabs, History & Navigation Trail ----------
  function upsertTab(path, name, line) {
    const idx = state.tabs.findIndex((t) => t.path === path);
    const label = name || path.split('/').pop() || path;
    if (idx !== -1) {
      state.tabs[idx].name = label;
      if (line) state.tabs[idx].line = line;
    } else {
      state.tabs.unshift({ path, name: label, line: line || 1 });
      if (state.tabs.length > 6) state.tabs.pop();
    }
    renderTabs();
  }

  function updateCurrentPosition(line, endLine) {
    const ln = Math.max(1, Math.floor(Number(line) || 1));
    const endLn = endLine ? Math.max(ln, Math.floor(Number(endLine) || ln)) : ln;
    const tab = state.tabs.find((t) => t.path === state.path);
    if (tab) tab.line = ln;
    const cur = state.history[state.histIdx];
    if (cur && cur.path === state.path) {
      cur.line = ln;
      cur.endLine = endLn;
    }
    const curHop = state.trail[state.trailIdx];
    if (curHop && curHop.path === state.path) {
      curHop.line = ln;
    }
  }

  function renderTabs() {
    if (state.tabs.length <= 1) {
      elTabs.hidden = true;
      elTabs.innerHTML = '';
      return;
    }
    elTabs.hidden = false;
    elTabs.innerHTML = state.tabs.map((t) => {
      const active = t.path === state.path;
      return `<div class="zl-cv-tab${active ? ' is-active' : ''}" role="presentation">`
        + `<button type="button" class="zl-cv-tab-btn" role="tab" aria-selected="${active ? 'true' : 'false'}" tabindex="${active ? '0' : '-1'}" data-tab-path="${hk(t.path)}" title="${hk(t.path)}">`
        + `<span class="zl-cv-tab-name">${h(t.name)}</span>`
        + `</button>`
        + `<button type="button" class="zl-cv-tab-x" data-tab-close="${hk(t.path)}" aria-label="Close ${hk(t.name)}" title="Close tab">×</button>`
        + `</div>`;
    }).join('');
  }

  function syncNavButtons() {
    $a('back').disabled = state.histIdx <= 0;
    $a('fwd').disabled = state.histIdx < 0 || state.histIdx >= state.history.length - 1;
  }

  function pushHistory(entry) {
    const cur = state.history[state.histIdx];
    if (cur && cur.path === entry.path && cur.line === entry.line && cur.endLine === entry.endLine && cur.query === entry.query) {
      return;
    }
    state.history = state.history.slice(0, state.histIdx + 1);
    state.history.push(entry);
    if (state.history.length > 50) state.history.shift();
    state.histIdx = state.history.length - 1;
    syncNavButtons();
  }

  const MAX_TRAIL_HOPS = 8;

  function recordTrailHop(path, name, line, internalOpts = {}) {
    const norm = normalizePath(path);
    if (!norm) return;
    const base = norm.split('/').pop() || name || norm;
    const hopLine = Math.max(1, Math.floor(Number(line) || 1));

    if (internalOpts.fromTrail && typeof internalOpts.trailIdx === 'number') {
      if (internalOpts.trailIdx >= 0 && internalOpts.trailIdx < state.trail.length) {
        state.trailIdx = internalOpts.trailIdx;
        renderTrail();
        return;
      }
    }

    if (internalOpts.fromHistory) {
      if (state.trailIdx > 0 && state.trail[state.trailIdx - 1]?.path === norm) {
        state.trailIdx -= 1;
        renderTrail();
        return;
      }
      if (state.trailIdx + 1 < state.trail.length && state.trail[state.trailIdx + 1]?.path === norm) {
        state.trailIdx += 1;
        renderTrail();
        return;
      }
    }

    const cur = state.trail[state.trailIdx];
    if (cur && cur.path === norm) {
      cur.name = base;
      if (line) cur.line = hopLine;
      renderTrail();
      return;
    }

    // Branching trims forward hops only when navigating to a new file
    state.trail = state.trail.slice(0, state.trailIdx + 1);
    state.trail.push({ path: norm, name: base, line: hopLine });
    if (state.trail.length > MAX_TRAIL_HOPS) {
      state.trail.shift();
    }
    state.trailIdx = state.trail.length - 1;
    renderTrail();
  }

  function renderTrail() {
    if (!elTrail) return;
    if (state.trail.length <= 1) {
      elTrail.hidden = true;
      elTrail.innerHTML = '';
      return;
    }
    elTrail.hidden = false;
    elTrail.innerHTML = state.trail.map((hop, idx) => {
      const isActive = idx === state.trailIdx;
      const isForward = idx > state.trailIdx;
      const lnText = hop.line > 1 ? `<span class="zl-cv-trail-ln">:${hop.line}</span>` : '';
      const sep = idx > 0 ? '<span class="zl-cv-trail-sep" aria-hidden="true">→</span>' : '';
      return `${sep}<button type="button" class="zl-cv-trail-hop${isActive ? ' is-active' : ''}${isForward ? ' is-forward' : ''}" data-trail-idx="${idx}" aria-current="${isActive ? 'step' : 'false'}" title="Jump to ${hk(hop.path)}${hop.line > 1 ? ':' + hop.line : ''}">${h(hop.name)}${lnText}</button>`;
    }).join('');
  }

  function jumpToTrailHop(idx) {
    const hopIdx = Math.floor(Number(idx));
    if (!Number.isFinite(hopIdx) || hopIdx < 0 || hopIdx >= state.trail.length) return;
    const hop = state.trail[hopIdx];
    if (!hop || !hop.path) return;
    updateCurrentPosition(state.selStart || state.hlStart || 1);
    open(hop.path, { line: hop.line || 1 }, { fromTrail: true, trailIdx: hopIdx });
  }

  // ---------- Compact Ego / Neighborhood Strip ----------
  const EGO_VISIBLE_LIMIT = 4;

  function buildEgoNeighborhood(path) {
    ensureFileIndex();
    const norm = normalizePath(path);
    if (!norm) return { current: null, inputs: [], outputs: [] };
    const G = getGraph();
    const fMeta = filesByPath.get(norm);
    const curName = (fMeta && fMeta.name) || norm.split('/').pop() || norm;
    const curNameUp = String(curName).toUpperCase();
    const fid = 'f:' + norm;
    const rels = buildFileRelations(norm);
    const secMap = new Map(rels.sections.map((s) => [s.key, s.items]));

    const inputs = [];
    const inPathSeen = new Set();
    const inSeen = new Set();
    const pushIn = (item) => {
      const pKey = item.path ? normalizePath(item.path).toUpperCase() : '';
      if (pKey) {
        if (inPathSeen.has(pKey)) return;
        inPathSeen.add(pKey);
      }
      const key = `${item.kind}:${(pKey || item.name).toUpperCase()}`;
      if (inSeen.has(key)) return;
      inSeen.add(key);
      inputs.push(item);
    };

    // 1. JCL Jobs invoking/feeding this file (exclude self and non-JCL online flows)
    for (const fl of [...(G.flows || []), ...(G.more_flows || [])]) {
      if (!fl || !fl.id) continue;
      const aboutPath = normalizePath(fl.about || '');
      if (aboutPath === norm) continue;
      const stepMatch = (fl.steps || []).some((st) => st && st.ref === fid);
      if (!stepMatch) continue;
      const firstFileStep = (fl.steps || []).find((st) => st && typeof st.ref === 'string' && st.ref.startsWith('f:'));
      const jobPath = aboutPath || (firstFileStep ? normalizePath(firstFileStep.ref.slice(2)) : '');
      if (jobPath === norm) continue;
      const jobMeta = jobPath ? filesByPath.get(jobPath) : null;
      const isJclFile = Boolean(jobMeta
        ? detectLang(jobMeta.l, jobMeta.kind, jobPath) === 'JCL'
        : (jobPath && detectLang('', '', jobPath) === 'JCL'));
      const isBatchFlowId = /^(?:all\.)?(?:job|chain)\./i.test(String(fl.id || ''));
      if (!isJclFile && !(isBatchFlowId && !jobMeta)) continue;
      pushIn({
        kind: 'jcl',
        tag: 'JCL',
        name: String((jobMeta && jobMeta.name) || fl.title || fl.id),
        path: jobPath,
        line: 0,
        target: curName,
      });
    }

    // 2. CICS / IMS Transactions targeting this file
    for (const r of G.routes || []) {
      if (!r || normalizePath(r.f) !== norm) continue;
      const label = String(r.p || r.name || r.m || 'TRAN').trim();
      pushIn({
        kind: 'tran',
        tag: String(r.m || 'TRAN').toUpperCase().slice(0, 6),
        name: label,
        path: '',
        line: Number(r.l) || 0,
        target: label,
      });
    }

    // 3. Caller programs & includer programs
    for (const it of secMap.get('calledBy') || []) {
      pushIn({
        kind: 'call',
        tag: 'CALLER',
        name: it.name,
        path: it.path || '',
        line: Number(it.targetLine) || 0,
        target: curName,
      });
    }
    for (const it of secMap.get('includedBy') || []) {
      pushIn({
        kind: 'copy',
        tag: 'INCL',
        name: it.name,
        path: it.path || '',
        line: Number(it.targetLine) || 0,
        target: curName,
      });
    }

    const outputs = [];
    const outSeen = new Set();
    const pushOut = (item) => {
      const key = `${item.kind}:${(item.path || item.name).toUpperCase()}`;
      if (outSeen.has(key)) return;
      outSeen.add(key);
      outputs.push(item);
    };

    // 1. Callees
    for (const it of secMap.get('calls') || []) {
      pushOut({
        kind: 'call',
        tag: 'CALL',
        name: it.name,
        path: it.path || '',
        line: (it.lines && it.lines[0]) || 0,
        target: it.name,
      });
    }

    // 2. Copybooks
    for (const it of secMap.get('copies') || []) {
      pushOut({
        kind: 'copy',
        tag: 'COPY',
        name: it.name,
        path: it.path || '',
        line: (it.lines && it.lines[0]) || 0,
        target: it.name,
      });
    }

    // 3. DB2 Tables & Datasets
    for (const it of secMap.get('data') || []) {
      pushOut({
        kind: 'data',
        tag: 'DATA',
        name: it.name,
        path: it.path || '',
        storeName: it.name,
        line: (it.lines && it.lines[0]) || 0,
        target: it.name,
      });
    }

    // 4. BMS Maps / Screens
    for (const s of G.screens || []) {
      if (!s) continue;
      const sp = normalizePath(s.file || '');
      const progMatch = (s.program && String(s.program).toUpperCase() === curNameUp)
        || (Array.isArray(s.programs) && s.programs.some((p) => String(p).toUpperCase() === curNameUp));
      if (sp !== norm && !progMatch) continue;
      const label = String(s.name || s.url || sp || 'Screen');
      pushOut({
        kind: 'screen',
        tag: 'MAP',
        name: label,
        path: sp && sp !== norm ? sp : '',
        line: 0,
        target: label,
      });
    }

    const dynamics = [];
    const dynSeen = new Set();
    if (normalizePath(state.path) === norm && state.analysis && Array.isArray(state.analysis.dynamics)) {
      for (const d of state.analysis.dynamics) {
        if (!d || typeof d !== 'object') continue;
        const ln = Math.floor(Number(d.line) || 0);
        if (ln < 1) continue;
        const label = formatDynamicEgoLabel(d);
        const key = `${ln}:${d.kind || ''}:${d.target || ''}`;
        if (dynSeen.has(key)) continue;
        dynSeen.add(key);
        dynamics.push({
          kind: 'dyn',
          dynKind: String(d.kind || '').trim(),
          tag: '⚡',
          name: label,
          target: String(d.target || '').trim(),
          detail: String(d.detail || '').trim(),
          path: '',
          line: ln,
        });
      }
    }

    return {
      current: {
        path: norm,
        name: curName,
        lang: detectLang(fMeta && fMeta.l, fMeta && fMeta.kind, norm),
        kind: (fMeta && fMeta.kind) || '',
      },
      inputs,
      outputs,
      dynamics,
    };
  }

  const EGO_DYN_LIMIT = 2;

  function renderEgoChipHtml(item, side) {
    const kindCls = item.kind ? ` is-${hk(item.kind)}` : '';
    const hasPath = Boolean(item.path);
    const titleBase = hasPath
      ? `Open ${item.path} (Shift+Click for Contract Split)`
      : (item.line
        ? (item.detail ? `L${item.line}: ${item.detail}` : `Jump to L${item.line}`)
        : item.name);
    const mainAttr = hasPath
      ? `data-ego-path="${hk(item.path)}" data-ego-side="${side}" data-ego-kind="${hk(item.kind)}" data-ego-target="${hk(item.target || item.name)}" data-ego-line="${Number(item.line) || 0}"`
      : (item.line ? `data-jump-line="${Number(item.line)}"` : '');
    const mainHtml = mainAttr
      ? `<button type="button" class="zl-cv-ego-chip-btn" ${mainAttr} title="${hk(titleBase)}"><span class="zl-cv-ego-chip-tag">${h(item.tag)}</span><span>${h(item.name)}</span></button>`
      : `<span class="zl-cv-ego-chip-btn" title="${hk(titleBase)}"><span class="zl-cv-ego-chip-tag">${h(item.tag)}</span><span>${h(item.name)}</span></span>`;
    const splitBtn = hasPath
      ? `<button type="button" class="zl-cv-ego-split" data-ego-contract-path="${hk(item.path)}" data-ego-contract-side="${side}" data-ego-contract-kind="${hk(item.kind)}" data-ego-contract-target="${hk(item.target || item.name)}" data-ego-contract-line="${Number(item.line) || 0}" title="Open Contract Split with ${hk(item.name)}" aria-label="Open Contract Split with ${hk(item.name)}">↔</button>`
      : '';
    return `<span class="zl-cv-ego-chip${kindCls}">${mainHtml}${splitBtn}</span>`;
  }

  function renderEgoStrip() {
    if (!elEgo) return;
    const visible = isEgoVisible();
    const toggleBtn = $a('neighborhood');
    if (toggleBtn) toggleBtn.setAttribute('aria-pressed', visible ? 'true' : 'false');
    if (!visible || !state.path) {
      elEgo.hidden = true;
      elEgo.innerHTML = '';
      return;
    }
    const ego = buildEgoNeighborhood(state.path);
    elEgo.hidden = false;
    const inShown = state.egoExpandIn ? ego.inputs : ego.inputs.slice(0, EGO_VISIBLE_LIMIT);
    const outShown = state.egoExpandOut ? ego.outputs : ego.outputs.slice(0, EGO_VISIBLE_LIMIT);
    const inMore = ego.inputs.length - inShown.length;
    const outMore = ego.outputs.length - outShown.length;

    const inHtml = inShown.length
      ? inShown.map((it) => renderEgoChipHtml(it, 'in')).join('')
        + (inMore > 0
          ? `<button type="button" class="zl-cv-ego-more" data-act="ego-more-in" title="Show all ${ego.inputs.length} inputs">+${inMore}</button>`
          : (state.egoExpandIn && ego.inputs.length > EGO_VISIBLE_LIMIT
            ? `<button type="button" class="zl-cv-ego-more" data-act="ego-more-in" title="Show fewer inputs">−less</button>` : ''))
      : '<span class="zl-cv-ego-empty">none</span>';

    const outHtml = outShown.length
      ? outShown.map((it) => renderEgoChipHtml(it, 'out')).join('')
        + (outMore > 0
          ? `<button type="button" class="zl-cv-ego-more" data-act="ego-more-out" title="Show all ${ego.outputs.length} outputs">+${outMore}</button>`
          : (state.egoExpandOut && ego.outputs.length > EGO_VISIBLE_LIMIT
            ? `<button type="button" class="zl-cv-ego-more" data-act="ego-more-out" title="Show fewer outputs">−less</button>` : ''))
      : '<span class="zl-cv-ego-empty">none</span>';

    const dynAll = Array.isArray(ego.dynamics) ? ego.dynamics : [];
    const dynShown = state.egoExpandDyn ? dynAll : dynAll.slice(0, EGO_DYN_LIMIT);
    const dynMore = dynAll.length - dynShown.length;
    const dynHtml = dynAll.length
      ? `<div class="zl-cv-ego-side is-dynamics"><span class="zl-cv-ego-lbl is-dyn">Runtime</span>`
        + dynShown.map((it) => renderEgoChipHtml(it, 'dyn')).join('')
        + (dynMore > 0
          ? `<button type="button" class="zl-cv-ego-more is-dyn" data-act="ego-more-dyn" title="Show all ${dynAll.length} dynamic runtime boundaries">+${dynMore}</button>`
          : (state.egoExpandDyn && dynAll.length > EGO_DYN_LIMIT
            ? `<button type="button" class="zl-cv-ego-more is-dyn" data-act="ego-more-dyn" title="Show fewer dynamic runtime boundaries">−less</button>` : ''))
        + `</div>`
      : '';

    const curLabel = (ego.current && ego.current.name) || state.label || state.path;
    elEgo.innerHTML = `<div class="zl-cv-ego-side is-inputs"><span class="zl-cv-ego-lbl">In</span>${inHtml}</div>`
      + `<span class="zl-cv-ego-arrow" aria-hidden="true">→</span>`
      + `<span class="zl-cv-ego-current" title="${hk(state.path)}">${h(curLabel)}</span>`
      + `<span class="zl-cv-ego-arrow" aria-hidden="true">→</span>`
      + `<div class="zl-cv-ego-side is-outputs"><span class="zl-cv-ego-lbl">Out</span>${outHtml}</div>`
      + dynHtml;
  }

  function toggleNeighborhood() {
    state.egoPref = !isEgoVisible();
    store.set('cv-ego', state.egoPref);
    renderEgoStrip();
    announce(state.egoPref ? 'Neighborhood strip shown' : 'Neighborhood strip hidden');
  }

  // ---------- Quick File Switcher (Ctrl+P / Breadcrumb) ----------
  function scoreFileMatch(file, rawQuery) {
    const q = String(rawQuery || '').trim().toLowerCase();
    if (!q) return 1;
    const p = String(file.p || '').toLowerCase();
    const base = p.split('/').pop() || p;
    const name = String(file.name || base).toLowerCase();
    if (name === q || base === q) return 1000;
    if (name.startsWith(q) || base.startsWith(q)) return 800 - base.length;
    if (name.includes(q) || base.includes(q)) return 600 - base.indexOf(q);
    if (p.includes(q)) return 400 - p.indexOf(q);
    // Fuzzy subsequence on path
    let qi = 0;
    let gaps = 0;
    for (let i = 0; i < p.length && qi < q.length; i++) {
      if (p[i] === q[qi]) qi += 1;
      else if (qi > 0) gaps += 1;
    }
    return qi === q.length ? Math.max(10, 200 - gaps) : 0;
  }

  function renderSwitcherList() {
    const G = getGraph();
    const files = Array.isArray(G.files) ? G.files : [];
    const q = (elSwitcherInput.value || '').trim();
    let ranked;
    if (!q) {
      const recentPaths = new Set(state.tabs.map((t) => t.path));
      const recent = state.tabs
        .map((t) => filesByPath.get(t.path) || { p: t.path, name: t.name, l: '' })
        .filter((f) => f && f.p);
      const rest = files.filter((f) => f && f.p && !recentPaths.has(f.p));
      ranked = recent.concat(rest).slice(0, 30);
    } else {
      ranked = files
        .map((f) => ({ f, score: scoreFileMatch(f, q) }))
        .filter((x) => x.score > 0)
        .sort((a, b) => b.score - a.score || String(a.f.p).localeCompare(String(b.f.p)))
        .slice(0, 30)
        .map((x) => x.f);
    }
    state.switcherItems = ranked;
    if (state.switcherIdx >= ranked.length) state.switcherIdx = 0;
    if (!ranked.length) {
      elSwitcherList.innerHTML = `<li style="padding:10px 8px;color:var(--zl-cv-muted);font-size:12px;">No matching files.</li>`;
      return;
    }
    elSwitcherList.innerHTML = ranked.map((f, idx) => {
      const active = idx === state.switcherIdx;
      const lang = detectLang(f.l, f.kind, f.p);
      return `<li role="option" aria-selected="${active ? 'true' : 'false'}">`
        + `<button type="button" class="zl-cv-sw-item${active ? ' is-active' : ''}" data-sw-path="${hk(f.p)}" data-sw-idx="${idx}">`
        + `<span class="zl-cv-sw-main"><span class="zl-cv-sw-name">${h(f.name || f.p.split('/').pop())}</span>`
        + `<span class="zl-cv-sw-path">${h(f.p)}</span></span>`
        + (lang && lang !== 'TEXT' ? `<span class="zl-cv-badge is-lang">${h(lang)}</span>` : '')
        + `</button></li>`;
    }).join('');
  }

  function openSwitcher() {
    closeAnnCard();
    ensureFileIndex();
    state.switcherOpen = true;
    state.switcherIdx = 0;
    elSwitcher.hidden = false;
    elCrumb?.setAttribute('aria-expanded', 'true');
    elSwitcherInput.value = '';
    renderSwitcherList();
    elSwitcherInput.focus();
  }

  function closeSwitcher(restoreFocus = true) {
    if (!state.switcherOpen) return;
    state.switcherOpen = false;
    elSwitcher.hidden = true;
    elCrumb?.setAttribute('aria-expanded', 'false');
    if (restoreFocus) elCrumb?.focus({ preventScroll: true });
  }

  // ---------- Floating Annotation Card ----------
  function closeAnnCard() {
    state.annLine = 0;
    if (elAnnCard) {
      elAnnCard.hidden = true;
      elAnnCard.innerHTML = '';
    }
  }

  function openAnnCard(lineNo, anchorEl) {
    const ann = buildLineAnnotations(state.path);
    const entry = ann.byLine.get(lineNo);
    const dynList = entry && Array.isArray(entry.dynamics) ? entry.dynamics : [];
    if (!entry || (!entry.rules.length && !entry.issues.length && !dynList.length)) {
      closeAnnCard();
      return;
    }
    state.annLine = lineNo;
    const items = [];
    for (const iss of entry.issues) {
      items.push(
        `<div class="zl-cv-ann-entry">`
        + `<div class="zl-cv-ann-entry-top"><span class="zl-cv-ann-tag is-sev-${hk(iss.severity)}">${h(iss.severity)}</span>`
        + (iss.kind ? `<span class="zl-cv-ann-meta">${h(iss.kind)}</span>` : '')
        + `</div>`
        + `<div class="zl-cv-ann-body">${h(iss.title)}</div>`
        + (iss.detail ? `<div class="zl-cv-ann-detail">${h(iss.detail)}</div>` : '')
        + `</div>`
      );
    }
    for (const d of dynList) {
      const kindLbl = formatDynKindLabel(d.kind);
      const detailText = d.detail || 'Runtime-resolved indirection.';
      const caveat = 'Static analysis cannot prove the runtime target.';
      const fullDetail = /static analysis|cannot prove/i.test(detailText)
        ? detailText
        : `${detailText} — ${caveat}`;
      items.push(
        `<div class="zl-cv-ann-entry is-dyn">`
        + `<div class="zl-cv-ann-entry-top"><span class="zl-cv-ann-tag is-dyn">⚡ DYNAMIC · ${h(kindLbl)}</span>`
        + (d.target ? `<span class="zl-cv-ann-meta">${h(d.target)}</span>` : '')
        + `</div>`
        + (d.target ? `<div class="zl-cv-ann-body">${h(d.target)}</div>` : '')
        + `<div class="zl-cv-ann-detail">${h(fullDetail)}</div>`
        + `</div>`
      );
    }
    for (const r of entry.rules) {
      const badge = r.kind === 'calculation' ? 'CALC' : 'RULE';
      items.push(
        `<div class="zl-cv-ann-entry">`
        + `<div class="zl-cv-ann-entry-top"><span class="zl-cv-ann-tag is-rule">${h(badge)}</span>`
        + (r.para ? `<span class="zl-cv-ann-meta">${h(r.para)}</span>` : '')
        + (r.fromProgram ? `<span class="zl-cv-ann-meta">via ${h(r.fromProgram.split('/').pop())}</span>` : '')
        + `</div>`
        + `<div class="zl-cv-ann-body">${h(r.text)}</div>`
        + `</div>`
      );
    }
    const totalCount = entry.issues.length + dynList.length + entry.rules.length;
    elAnnCard.innerHTML = `<div class="zl-cv-ann-card-hdr">`
      + `<span>Line ${lineNo} · ${totalCount} annotation${totalCount === 1 ? '' : 's'}</span>`
      + `<button type="button" class="zl-cv-btn" data-act="ann-close" aria-label="Close annotations" title="Close (Esc)">${ICO.close}</button>`
      + `</div>${items.join('')}`;
    elAnnCard.hidden = false;
    positionFloatingCard(elAnnCard, anchorEl);
  }

  function positionFloatingCard(cardEl, anchorEl) {
    if (!cardEl || !anchorEl || typeof anchorEl.getBoundingClientRect !== 'function') return;
    const host = elBody || elViewport.parentNode;
    const bodyRect = host && typeof host.getBoundingClientRect === 'function' ? host.getBoundingClientRect() : null;
    const btnRect = anchorEl.getBoundingClientRect();
    if (bodyRect && bodyRect.height > 0 && btnRect && typeof btnRect.top === 'number') {
      const relTop = Math.max(8, Math.min(bodyRect.height - 140, Math.round(btnRect.top - bodyRect.top + 22)));
      cardEl.style.top = `${relTop}px`;
    }
  }

  // ---------- Floating Popover (Paragraph Callers & Multi-JCL Bindings) ----------
  function closePopover() {
    state.popoverOpen = false;
    if (elPopover) {
      elPopover.hidden = true;
      elPopover.innerHTML = '';
    }
  }

  function openPopover(titleHtml, bodyHtml, anchorEl) {
    closeAnnCard();
    closeMoreMenu();
    state.popoverOpen = true;
    elPopover.innerHTML = `<div class="zl-cv-pop-hdr"><span>${titleHtml}</span>`
      + `<button type="button" class="zl-cv-btn" data-act="popover-close" aria-label="Close popover" title="Close (Esc)">${ICO.close}</button>`
      + `</div>${bodyHtml}`;
    elPopover.hidden = false;
    positionFloatingCard(elPopover, anchorEl);
  }

  function closeMoreMenu() {
    state.moreMenuOpen = false;
    if (elMoreMenu) elMoreMenu.hidden = true;
    const btn = $a('ftr-more');
    if (btn) btn.setAttribute('aria-expanded', 'false');
  }

  function toggleMoreMenu() {
    state.moreMenuOpen = !state.moreMenuOpen;
    if (elMoreMenu) elMoreMenu.hidden = !state.moreMenuOpen;
    const btn = $a('ftr-more');
    if (btn) btn.setAttribute('aria-expanded', state.moreMenuOpen ? 'true' : 'false');
  }

  // ---------- Paragraph Lenses & Bidirectional JCL <-> COBOL Bindings ----------
  function isCobolProgram() {
    if (state.lang !== 'COBOL') return false;
    const k = String(state.kind || '').toLowerCase();
    return k !== 'copybook' && k !== 'test';
  }

  function buildParagraphLensMap() {
    const map = new Map();
    if (state.lang !== 'COBOL') return map;
    const paras = state.analysis && Array.isArray(state.analysis.paragraphs) ? state.analysis.paragraphs : null;
    if (paras && paras.length) {
      for (const p of paras) {
        if (!p || !p.line) continue;
        const ln = Math.max(1, Math.floor(Number(p.line) || 0));
        map.set(ln, {
          name: String(p.name || ''),
          line: ln,
          complexity: Number(p.complexity) || 0,
          performedBy: Array.isArray(p.performedBy) ? p.performedBy : [],
        });
      }
      return map;
    }
    const G = getGraph();
    const cx = G.code && G.code[state.path] && G.code[state.path].complexity;
    if (cx && cx.worst) {
      const worstUp = String(cx.worst).toUpperCase();
      for (const sym of state.outline || []) {
        if (sym && sym.name && String(sym.name).toUpperCase() === worstUp && sym.line) {
          const ln = Math.max(1, Math.floor(Number(sym.line) || 0));
          map.set(ln, {
            name: String(sym.name),
            line: ln,
            complexity: Number(cx.max) || 0,
            performedBy: [],
          });
          break;
        }
      }
    }
    return map;
  }

  function buildJclDdBindingMap() {
    const map = new Map();
    if (state.lang !== 'JCL') return map;
    ensureFileIndex();
    const dds = (state.analysis && Array.isArray(state.analysis.dds) && state.analysis.dds.length)
      ? state.analysis.dds
      : extractFallbackJclDds(state.lines, state.startLine);
    for (const item of dds) {
      if (!item || !item.dd || !item.pgm || !item.line) continue;
      const target = resolveXrefTarget(item.pgm, 'program', state.path);
      if (!target || !target.p) continue;
      const ln = Math.max(1, Math.floor(Number(item.line) || 0));
      if (!map.has(ln)) {
        map.set(ln, {
          step: String(item.step || ''),
          pgm: String(item.pgm),
          dd: String(item.dd).toUpperCase(),
          dsn: String(item.dsn || ''),
          line: ln,
          targetPath: target.p,
          targetName: target.name || String(item.pgm),
        });
      }
    }
    return map;
  }

  function findJclBindingsForCobolDd(ddName, cobolPath) {
    const ddUp = String(ddName || '').trim().toUpperCase();
    if (!ddUp) return [];
    ensureFileIndex();
    const G = getGraph();
    const fid = 'f:' + cobolPath;
    const callingJclPaths = new Set();
    for (const l of G.links || []) {
      if (l && l.b === fid && typeof l.a === 'string' && l.a.startsWith('f:')) {
        callingJclPaths.add(normalizePath(l.a.slice(2)));
      }
    }
    for (const fl of [...(G.flows || []), ...(G.more_flows || [])]) {
      if (!fl) continue;
      const about = normalizePath(fl.about || '');
      if (about && (fl.steps || []).some((st) => st && st.ref === fid)) {
        callingJclPaths.add(about);
      }
    }
    const direct = [];
    const fallback = [];
    const seen = new Set();
    const crud = G.crud || {};
    const members = Array.isArray(crud.members) ? crud.members : [];
    const stores = Array.isArray(crud.stores) ? crud.stores : [];
    for (const entry of Array.isArray(crud.disp) ? crud.disp : []) {
      if (!Array.isArray(entry) || entry.length < 3) continue;
      const mem = members[entry[0]];
      const st = stores[entry[1]];
      const uses = Array.isArray(entry[2]) ? entry[2] : [];
      if (!mem || !mem.ref) continue;
      const jclPath = normalizePath(mem.ref);
      if (!jclPath || jclPath === cobolPath) continue;
      const jobName = String(mem.name || jclPath.split('/').pop() || jclPath);
      const dsn = String((st && st.name) || '');
      for (const u of uses) {
        if (!Array.isArray(u)) continue;
        const step = String(u[0] || '');
        const uDd = String(u[1] || '').toUpperCase();
        const uLine = Math.max(0, Math.floor(Number(u[4]) || 0));
        if (uDd !== ddUp) continue;
        const key = `${jclPath}|${step}|${uDd}|${uLine}`;
        if (seen.has(key)) continue;
        seen.add(key);
        const rec = { job: jobName, step, dd: uDd, dsn, path: jclPath, line: uLine };
        if (callingJclPaths.has(jclPath)) direct.push(rec);
        else fallback.push(rec);
      }
    }
    if (direct.length) return direct;
    if (fallback.length) return fallback;
    // Secondary fallback: G.flows where step metadata names a DD
    for (const fl of [...(G.flows || []), ...(G.more_flows || [])]) {
      if (!fl || !fl.about) continue;
      const jclPath = normalizePath(fl.about);
      if (!jclPath || jclPath === cobolPath) continue;
      const jobName = String(fl.title || fl.id || jclPath.split('/').pop() || jclPath);
      for (const st of fl.steps || []) {
        if (!st || st.ref !== fid) continue;
        const dds = Array.isArray(st.dds) ? st.dds : (st.dd ? [st.dd] : []);
        for (const d of dds) {
          const dName = typeof d === 'string' ? d : (d && d.dd);
          if (String(dName || '').toUpperCase() !== ddUp) continue;
          const stepName = String(st.step || st.name || '');
          const ln = typeof d === 'object' && d ? (Number(d.line) || 0) : 0;
          const dsn = typeof d === 'object' && d ? String(d.dsn || '') : '';
          const key = `${jclPath}|${stepName}|${ddUp}|${ln}`;
          if (seen.has(key)) continue;
          seen.add(key);
          fallback.push({ job: jobName, step: stepName, dd: ddUp, dsn, path: jclPath, line: ln });
        }
      }
    }
    return fallback;
  }

  function buildCobolAssignBindingMap() {
    const map = new Map();
    if (state.lang !== 'COBOL') return map;
    const assigns = (state.analysis && Array.isArray(state.analysis.assigns) && state.analysis.assigns.length)
      ? state.analysis.assigns
      : extractFallbackCobolAssigns(state.lines, state.startLine, state.isFixedCobol);
    for (const asg of assigns) {
      if (!asg || !asg.dd || !asg.line) continue;
      const bindings = findJclBindingsForCobolDd(asg.dd, state.path);
      if (!bindings.length) continue;
      const ln = Math.max(1, Math.floor(Number(asg.line) || 0));
      if (!map.has(ln)) {
        map.set(ln, { dd: String(asg.dd).toUpperCase(), fileName: String(asg.fileName || ''), line: ln, bindings });
      }
    }
    return map;
  }

  function openParagraphCallersPopover(lineNo, anchorEl) {
    const p = lastRenderCtx && lastRenderCtx.paraMap ? lastRenderCtx.paraMap.get(lineNo) : null;
    if (!p) return;
    const callers = Array.isArray(p.performedBy) ? p.performedBy : [];
    const title = `${h(p.name)} · ${callers.length} ${callers.length === 1 ? 'caller' : 'callers'}`
      + (p.complexity ? ` · cx ${p.complexity}` : '');
    const body = callers.length
      ? `<ul class="zl-cv-pop-list">${callers.map((c) => (
        `<li><button type="button" class="zl-cv-pop-item" data-pop-jump-line="${Math.max(1, Number(c.line) || 1)}">`
        + `<span>${h(c.name || 'PROCEDURE')}</span><span class="zl-cv-pop-meta">L${Math.max(1, Number(c.line) || 1)}</span>`
        + `</button></li>`
      )).join('')}</ul>`
      : `<div class="zl-cv-pop-empty">No PERFORM callers found inside this program.</div>`;
    openPopover(title, body, anchorEl);
  }

  function openCobolBindingsPopover(lineNo, anchorEl) {
    const entry = lastRenderCtx && lastRenderCtx.cblMap ? lastRenderCtx.cblMap.get(lineNo) : null;
    if (!entry || !entry.bindings.length) return;
    if (entry.bindings.length === 1) {
      const b = entry.bindings[0];
      updateCurrentPosition(lineNo, lineNo);
      open(b.path, {
        line: b.line || 0,
        query: b.line ? '' : entry.dd,
        context: `DD ${entry.dd} · ${b.job}${b.step ? '.' + b.step : ''}`,
      });
      return;
    }
    const title = `JCL bindings for DD ${h(entry.dd)} (${entry.bindings.length})`;
    const body = `<ul class="zl-cv-pop-list">${entry.bindings.map((b) => (
      `<li><button type="button" class="zl-cv-pop-item" data-pop-open-path="${hk(b.path)}" data-pop-open-line="${b.line || 0}" data-pop-open-dd="${hk(entry.dd)}">`
      + `<span>${h(b.job + (b.step ? '.' + b.step : ''))}</span>`
      + `<span class="zl-cv-pop-meta">${h(b.dsn ? `${b.dsn}${b.line ? ' · L' + b.line : ''}` : (b.line ? 'L' + b.line : b.path))}</span>`
      + `</button></li>`
    )).join('')}</ul>`;
    openPopover(title, body, anchorEl);
  }

  // ---------- Inline COPY / INCLUDE Peek ----------
  async function apiFetchCopybook(path, member, signal) {
    let url = '/api/source?';
    if (path) url += 'path=' + encodeURIComponent(path);
    else url += 'symbol=' + encodeURIComponent(member) + '&kind=copybook';
    url += '&start=1&end=200&outline=0';
    const resp = await fetch(url, {
      headers: { 'X-Floorplan-Token': String(window.FLOORPLAN_SERVER?.token || '') },
      signal,
    });
    const data = await resp.json().catch(() => ({ error: `HTTP ${resp.status}`, code: 'error' }));
    if (!resp.ok) {
      throw Object.assign(new Error(data.error || `HTTP ${resp.status}`), data, { status: resp.status });
    }
    return data;
  }

  function buildPeekCardHtml(lineNo, peek) {
    if (!peek) return '';
    const resolved = peek.resolvedPath || peek.path || '';
    const lineMeta = peek.totalLines ? `${peek.totalLines} lines` : (peek.lines && peek.lines.length ? `${peek.lines.length} lines` : '');
    const repBadge = peek.hasReplacing
      ? `<span class="zl-cv-peek-rep" title="${hk('REPLACING ' + (peek.replacingText || ''))}">REPLACING${peek.replacingText ? ': ' + h(peek.replacingText) : ' active'}</span>`
      : '';
    const acts = `<div class="zl-cv-peek-acts">`
      + (resolved ? `<button type="button" class="zl-cv-btn" data-peek-open="${hk(resolved)}" title="Open full file">Open full file</button>` : '')
      + (resolved ? `<button type="button" class="zl-cv-btn" data-peek-split="${hk(resolved)}" title="Open in split pane">Open in split</button>` : '')
      + `<button type="button" class="zl-cv-btn" data-peek-close="${lineNo}" aria-label="Close peek" title="Close peek">${ICO.close}</button>`
      + `</div>`;

    let bodyHtml;
    if (peek.loading) {
      bodyHtml = `<div class="zl-cv-peek-msg">Loading ${h(peek.member)}…</div>`;
    } else if (peek.error) {
      bodyHtml = `<div class="zl-cv-peek-msg">${h(peek.error)}</div>`;
    } else if (peek.lines && peek.lines.length) {
      const lang = peek.lang || 'COBOL';
      const isFixed = Boolean(peek.isFixed);
      const rows = peek.lines.map((lnText, i) => {
        const lnNum = (peek.startLine || 1) + i;
        const hi = highlightLine(lnText, lang, resolved, lang === 'COBOL' ? isFixed : undefined);
        return `<div class="zl-cv-row"><span class="zl-cv-ln">${lnNum}</span><span class="zl-cv-code">${hi}</span></div>`;
      }).join('');
      const truncNote = peek.truncated
        ? `<div class="zl-cv-peek-msg">${h(peek.offlineLabel || 'Showing first lines of copybook')}</div>`
        : '';
      bodyHtml = `<div class="zl-cv-peek-body">${rows}${truncNote}</div>`;
    } else {
      bodyHtml = `<div class="zl-cv-peek-msg">${h(peek.offlineLabel || 'Source unavailable offline — run `lu floorplan serve` to expand copybook source.')}</div>`;
    }

    return `<div class="zl-cv-peek" data-peek-for="${lineNo}">`
      + `<div class="zl-cv-peek-hdr">`
      + `<span class="zl-cv-peek-title"><span>${h(peek.member)}</span>`
      + (resolved ? `<span class="zl-cv-peek-sub">${h(resolved)}</span>` : '')
      + (lineMeta ? `<span class="zl-cv-peek-sub">· ${h(lineMeta)}</span>` : '')
      + `${repBadge}</span>`
      + `${acts}</div>${bodyHtml}</div>`;
  }

  function syncPeekDom(lineNo) {
    const prevTop = elViewport.scrollTop;
    const prevLeft = elViewport.scrollLeft || 0;
    const peek = state.peeks.get(lineNo);
    const toggleBtn = elViewport.querySelector(`[data-peek-line="${lineNo}"]`);
    if (toggleBtn) {
      toggleBtn.classList.toggle('is-active', Boolean(peek));
      toggleBtn.setAttribute('aria-expanded', peek ? 'true' : 'false');
    }
    const existing = elViewport.querySelector(`.zl-cv-peek[data-peek-for="${lineNo}"]`);
    if (!peek) {
      if (existing && typeof existing.remove === 'function') {
        existing.remove();
      } else {
        renderCodeViewport(lineNo || getVisibleLine());
      }
      elViewport.scrollTop = prevTop;
      if (typeof elViewport.scrollLeft === 'number') elViewport.scrollLeft = prevLeft;
      return;
    }
    const html = buildPeekCardHtml(lineNo, peek);
    if (existing) {
      existing.outerHTML = html;
      elViewport.scrollTop = prevTop;
      if (typeof elViewport.scrollLeft === 'number') elViewport.scrollLeft = prevLeft;
      return;
    }
    const row = elViewport.querySelector(`.zl-cv-row[data-line="${lineNo}"]`);
    if (row && typeof row.insertAdjacentHTML === 'function') {
      row.insertAdjacentHTML('afterend', html);
    } else {
      renderCodeViewport(lineNo || getVisibleLine());
    }
    elViewport.scrollTop = prevTop;
    if (typeof elViewport.scrollLeft === 'number') elViewport.scrollLeft = prevLeft;
  }

  function togglePeek(lineNo, member, rawPath, hasReplacing, replacingText) {
    if (state.peeks.has(lineNo)) {
      state.peeks.delete(lineNo);
      syncPeekDom(lineNo);
      return;
    }
    const resolvedPath = normalizePath(rawPath) || resolveMemberPath(member);
    const cacheKey = resolvedPath || `sym:${String(member || '').toUpperCase()}`;
    const peek = {
      member: String(member || ''),
      path: resolvedPath,
      resolvedPath,
      hasReplacing: Boolean(hasReplacing),
      replacingText: String(replacingText || ''),
      loading: false,
      error: '',
      lines: [],
      startLine: 1,
      totalLines: 0,
      lang: detectLang('', 'copybook', resolvedPath || `${member}.cpy`),
      isFixed: false,
      truncated: false,
      offlineLabel: '',
    };
    state.peeks.set(lineNo, peek);

    const applyPayloadToPeek = (data) => {
      peek.loading = false;
      peek.error = '';
      peek.resolvedPath = data.path || peek.resolvedPath;
      peek.lang = detectLang(data.language, data.kind || 'copybook', peek.resolvedPath || `${peek.member}.cpy`);
      peek.lines = Array.isArray(data.lines) ? data.lines.slice(0, 200) : [];
      peek.startLine = Number(data.startLine) || 1;
      peek.totalLines = Number(data.totalLines) || peek.lines.length;
      peek.truncated = Boolean(data.hasMore || data.truncated || (Array.isArray(data.lines) && data.lines.length > 200));
      peek.isFixed = peek.lang === 'COBOL' ? detectFixedCobolFile(peek.lines) : false;
    };

    if (isLiveSource()) {
      const fullCached = cacheGet(cacheKey);
      const splitCached = splitCacheGet(cacheKey);
      const cached = (fullCached && (Number(fullCached.startLine) || 1) === 1 ? fullCached : null)
        || (splitCached && (Number(splitCached.startLine) || 1) === 1 ? splitCached : null)
        || peekCacheGet(cacheKey);
      if (cached) {
        applyPayloadToPeek(cached);
        syncPeekDom(lineNo);
        return;
      }
      peek.loading = true;
      syncPeekDom(lineNo);
      const reqOwner = state.path;
      if (typeof fetch !== 'function') return;
      apiFetchCopybook(resolvedPath, member).then((data) => {
        if (state.path !== reqOwner || !state.peeks.has(lineNo)) return;
        peekCacheSet(data.path || cacheKey, data);
        if (!resolvedPath) peekCacheSet(cacheKey, data);
        applyPayloadToPeek(data);
        syncPeekDom(lineNo);
      }).catch((err) => {
        if (state.path !== reqOwner || !state.peeks.has(lineNo)) return;
        peek.loading = false;
        peek.error = (err && err.error) || `Could not load ${member}`;
        syncPeekDom(lineNo);
      });
      return;
    }

    // Offline fallback: embedded excerpt if available
    const ex = resolvedPath ? findEmbeddedExcerpt(resolvedPath, {}) : null;
    if (ex) {
      peek.lines = ex.text.split(/\r\n|\n|\r/);
      peek.startLine = ex.startLine;
      peek.totalLines = peek.lines.length;
      peek.truncated = Boolean(ex.truncated);
      peek.offlineLabel = `${ex.sourceLabel} (static export)`;
      peek.isFixed = peek.lang === 'COBOL' ? detectFixedCobolFile(peek.lines) : false;
    } else {
      peek.offlineLabel = 'Copybook source unavailable in static export — run `lu floorplan serve` to expand.';
    }
    syncPeekDom(lineNo);
  }

  // ---------- Dual-Pane / Split View ----------
  function buildSplitSuggestions(rawQuery) {
    ensureFileIndex();
    const G = getGraph();
    const files = Array.isArray(G.files) ? G.files : [];
    const q = String(rawQuery || '').trim();
    const rels = buildFileRelations(state.path);
    const groupOrder = [
      ['copies', 'Copybook'],
      ['screens', 'Screen'],
      ['calls', 'Callee'],
      ['jobs', 'JCL Job'],
      ['calledBy', 'Caller'],
      ['includedBy', 'Includer'],
      ['data', 'Data'],
    ];
    const relTagByPath = new Map();
    const relatedList = [];
    for (const [secKey, tag] of groupOrder) {
      const sec = rels.sections.find((s) => s.key === secKey);
      if (!sec) continue;
      for (const it of sec.items) {
        if (!it.path || it.path === state.path || relTagByPath.has(it.path)) continue;
        relTagByPath.set(it.path, tag);
        const fObj = filesByPath.get(it.path) || { p: it.path, name: it.name, l: '' };
        relatedList.push({ f: fObj, tag });
      }
    }
    if (!q) {
      const rest = files
        .filter((f) => f && f.p && f.p !== state.path && !relTagByPath.has(f.p))
        .map((f) => ({ f, tag: '' }));
      return relatedList.concat(rest).slice(0, 40);
    }
    return files
      .filter((f) => f && f.p && f.p !== state.path)
      .map((f) => ({
        f,
        tag: relTagByPath.get(f.p) || '',
        score: scoreFileMatch(f, q) + (relTagByPath.has(f.p) ? 40 : 0),
      }))
      .filter((x) => x.score > 0)
      .sort((a, b) => b.score - a.score || String(a.f.p).localeCompare(String(b.f.p)))
      .slice(0, 40)
      .map(({ f, tag }) => ({ f, tag }));
  }

  function renderSplitHeader() {
    const sp = state.split;
    if (!elSplitCrumb) return;
    if (!sp.path) {
      elSplitCrumb.innerHTML = `<span class="zl-cv-crumb-name">Pick a file…</span><span class="zl-cv-crumb-chev" aria-hidden="true">${ICO.chevDown}</span>`;
      elSplitCrumb.title = 'Choose file for split pane';
      if (elSplitBadge) {
        elSplitBadge.hidden = true;
        elSplitBadge.textContent = '';
      }
      return;
    }
    const slash = sp.path.lastIndexOf('/');
    const dir = slash >= 0 ? sp.path.slice(0, slash + 1) : '';
    const base = slash >= 0 ? sp.path.slice(slash + 1) : sp.label;
    elSplitCrumb.title = `${sp.path} — click to switch split file`;
    elSplitCrumb.innerHTML = `${dir ? `<span class="zl-cv-crumb-dir">${h(dir)}</span>` : ''}<span class="zl-cv-crumb-name">${h(base)}</span><span class="zl-cv-crumb-chev" aria-hidden="true">${ICO.chevDown}</span>`;
    if (elSplitBadge) {
      if (sp.splitLabel) {
        elSplitBadge.hidden = false;
        elSplitBadge.textContent = sp.splitLabel;
        elSplitBadge.title = sp.splitLabel;
      } else {
        elSplitBadge.hidden = true;
        elSplitBadge.textContent = '';
      }
    }
  }

  function renderSplitPicker() {
    if (!elSplitPicker || !elSplitPickerList) return;
    elSplitPicker.hidden = !state.split.pickerOpen;
    if (!state.split.pickerOpen) return;
    const q = elSplitPickerInput ? elSplitPickerInput.value : '';
    const items = buildSplitSuggestions(q);
    state.split.pickerItems = items;
    if (!items.length) {
      elSplitPickerList.innerHTML = `<li style="padding:8px;color:var(--zl-cv-muted);font-size:12px;">No matching files.</li>`;
      return;
    }
    elSplitPickerList.innerHTML = items.map(({ f, tag }) => {
      const lang = detectLang(f.l, f.kind, f.p);
      return `<li role="option"><button type="button" class="zl-cv-sw-item" data-split-pick-path="${hk(f.p)}">`
        + `<span class="zl-cv-sw-main"><span class="zl-cv-sw-name">${h(f.name || f.p.split('/').pop())}</span>`
        + `<span class="zl-cv-sw-path">${h(f.p)}</span></span>`
        + (tag ? `<span class="zl-cv-badge">${h(tag)}</span>` : (lang && lang !== 'TEXT' ? `<span class="zl-cv-badge is-lang">${h(lang)}</span>` : ''))
        + `</button></li>`;
    }).join('');
  }

  function scrollSplitToLine(lineNo, behavior) {
    const sp = state.split;
    if (!elSplitViewport || !lineNo || lineNo < sp.startLine || lineNo > sp.endLine) return;
    const vh = elSplitViewport.clientHeight || 400;
    const targetRow = elSplitViewport.querySelector(`.zl-cv-row[data-split-line="${lineNo}"]`);
    let estTop;
    if (targetRow && typeof targetRow.offsetTop === 'number' && targetRow.offsetTop > 0) {
      estTop = Math.max(0, targetRow.offsetTop - Math.floor(vh * 0.35));
    } else {
      estTop = Math.max(0, (lineNo - sp.startLine) * getLineHeightPx() - Math.floor(vh * 0.35));
    }
    if (typeof elSplitViewport.scrollTo === 'function') {
      elSplitViewport.scrollTo({ top: estTop, behavior: behavior || 'smooth' });
    } else {
      elSplitViewport.scrollTop = estTop;
    }
  }

  function renderSplitViewport(opts = {}) {
    if (!elSplitViewport) return;
    const sp = state.split;
    if (!sp.open) return;
    if (!sp.path) {
      elSplitViewport.innerHTML = `<div class="zl-cv-state"><div class="zl-cv-card"><p>Choose a related copybook, screen, callee, or workspace file above to inspect side-by-side.</p></div></div>`;
      return;
    }
    if (sp.loading) {
      elSplitViewport.innerHTML = renderLoadingSkeletonHtml(sp.path, 10);
      return;
    }
    if (sp.error) {
      const info = describeSourceError(sp.error);
      elSplitViewport.innerHTML = `<div class="zl-cv-state"><div class="zl-cv-card">`
        + `<h3>${h(info.title)}</h3>`
        + `<p>${h(info.detail)}</p>`
        + (info.cmd
          ? `<div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-top:6px;"><span class="zl-cv-cmd"><code>${h(info.cmd)}</code><button type="button" class="zl-cv-btn" data-act="copy-serve" data-cmd="${hk(info.cmd)}" title="Copy command">${ICO.copy}<span>Copy</span></button></span></div>`
          : '')
        + `</div></div>`;
      return;
    }
    if (sp.lines.length) {
      const colCls = (sp.lang === 'COBOL' && sp.isFixedCobol) ? ' has-col-guides' : '';
      const wrapCls = state.wrap ? ' is-wrap' : '';
      const syncSet = state.diagramSync && state.diagramSync.active
        ? findSyncMatchedLines(sp.path, sp.lines, sp.startLine, sp.lang, sp.isFixedCobol, state.diagramSync)
        : null;
      const rows = sp.lines.map((txt, i) => {
        const ln = sp.startLine + i;
        const isHl = sp.hlStart > 0 && ln === sp.hlStart;
        const isSync = Boolean(syncSet && syncSet.has(ln));
        const hi = highlightLine(txt, sp.lang, sp.path, sp.lang === 'COBOL' ? sp.isFixedCobol : undefined);
        return `<div class="zl-cv-row${isHl ? ' is-hl' : ''}${isSync ? ' is-sync-match' : ''}" data-split-line="${ln}"><span class="zl-cv-ln">${ln}</span><span class="zl-cv-code">${hi}</span></div>`;
      }).join('');
      const banner = sp.offlineExcerpt
        ? `<div class="zl-cv-banner is-offline"><div class="zl-cv-banner-msg"><span class="zl-cv-banner-dot"></span><span>${h(sp.offlineExcerpt.sourceLabel)} (static export)</span></div></div>`
        : '';
      elSplitViewport.innerHTML = `${banner}<div class="zl-cv-lines${colCls}${wrapCls}">${rows}</div>`;
      if (!opts.skipAutoScroll && sp.hlStart && sp.hlStart >= sp.startLine && sp.hlStart <= sp.endLine) {
        scrollSplitToLine(sp.hlStart, 'smooth');
      }
      return;
    }
    const f = filesByPath.get(sp.path);
    elSplitViewport.innerHTML = `<div class="zl-cv-state"><div class="zl-cv-card">`
      + `<h3>${h(sp.label || sp.path)}</h3>`
      + `<p>${h((f && f.d) || 'Static export — run `lu floorplan serve` to view full source side-by-side.')}</p>`
      + `<p style="font-family:var(--mono);font-size:11.5px;">${h(sp.path)}${f && f.loc ? ` · ${f.loc} lines` : ''}</p>`
      + `</div></div>`;
  }

  function applySplitPayload(data, targetLine, opts = {}) {
    const sp = state.split;
    sp.loading = false;
    sp.error = null;
    sp.offlineExcerpt = null;
    sp.offlineSummary = false;
    sp.path = data.path || sp.path;
    sp.label = opts.preserveLabel
      ? (sp.label || data.name || sp.path.split('/').pop())
      : (data.name || sp.label || sp.path.split('/').pop());
    sp.lang = detectLang(data.language, data.kind, sp.path);
    sp.kind = data.kind || '';
    sp.etag = data.etag || '';
    sp.lines = Array.isArray(data.lines) ? data.lines : [];
    sp.startLine = Number(data.startLine) || 1;
    sp.endLine = Number(data.endLine) || (sp.startLine + sp.lines.length - 1);
    sp.totalLines = Number(data.totalLines) || sp.lines.length;
    sp.isFixedCobol = sp.lang === 'COBOL' ? detectFixedCobolFile(sp.lines) : false;
    sp.hlStart = targetLine || 0;
    renderSplitHeader();
    renderSplitViewport({ skipAutoScroll: Boolean(opts.skipAutoScroll) });
  }

  async function reloadSplitFile() {
    const sp = state.split;
    if (!state.open || !sp.open || !sp.path || !isLiveSource() || typeof fetch !== 'function') return;
    const reqPath = sp.path;
    const prevStart = sp.startLine || 1;
    const prevEnd = Math.max(prevStart + 1999, sp.endLine || 0);
    const prevLine = sp.hlStart || 0;
    const prevLabel = sp.label;
    const prevSplitLabel = sp.splitLabel;
    const prevEtag = sp.etag || '';
    const prevScrollTop = elSplitViewport ? elSplitViewport.scrollTop : 0;
    const prevScrollLeft = elSplitViewport && typeof elSplitViewport.scrollLeft === 'number'
      ? elSplitViewport.scrollLeft
      : 0;

    if (sp.fetchCtrl) {
      try { sp.fetchCtrl.abort(); } catch {}
    }
    const ctrl = new AbortController();
    sp.fetchCtrl = ctrl;
    sp.loading = true;
    const reqOpts = prevLine > 0
      ? { line: prevLine, outline: false, etag: prevEtag }
      : { start: prevStart, end: prevEnd, outline: false, etag: prevEtag };
    try {
      const data = await apiFetchSource(reqPath, reqOpts, ctrl.signal);
      if (sp.fetchCtrl !== ctrl || !state.open || !sp.open || sp.path !== reqPath) return;
      sp.loading = false;
      if (data && data.notModified) return;
      splitCacheSet(reqPath, data);
      sp.label = prevLabel;
      sp.splitLabel = prevSplitLabel;
      const total = Number(data.totalLines) || (Array.isArray(data.lines) ? data.lines.length : 0);
      const endLine = Number(data.endLine) || ((Number(data.startLine) || 1) + (Array.isArray(data.lines) ? data.lines.length : 0) - 1);
      const maxL = total || endLine || 0;
      const nextHl = prevLine && maxL ? Math.min(prevLine, maxL) : prevLine;
      applySplitPayload(data, nextHl, { preserveLabel: true, skipAutoScroll: true });
      if (elSplitViewport) {
        elSplitViewport.scrollTop = prevScrollTop;
        if (typeof elSplitViewport.scrollLeft === 'number') elSplitViewport.scrollLeft = prevScrollLeft;
      }
    } catch (err) {
      if (sp.fetchCtrl !== ctrl) return;
      sp.loading = false;
      if (err && err.name === 'AbortError') return;
      if (err && (err.status === 404 || err.code === 'not_found')) {
        sp.lines = [];
        sp.totalLines = 0;
        sp.error = { code: 'not_found', error: err.error || 'File not found on disk' };
        renderSplitHeader();
        renderSplitViewport({ skipAutoScroll: true });
      }
    }
  }

  function openSplit(rawPath, opts = {}) {
    ensureFileIndex();
    const sp = state.split;
    sp.open = true;
    if (elSplitPane) elSplitPane.hidden = false;
    drawer.classList.add('has-split');
    $a('split')?.setAttribute('aria-pressed', 'true');
    syncShellLayout();

    const path = normalizePath(rawPath || '');
    if (!path) {
      sp.pickerOpen = true;
      sp.splitLabel = '';
      renderSplitHeader();
      if (elSplitPickerInput) elSplitPickerInput.value = '';
      renderSplitPicker();
      renderSplitViewport();
      elSplitPickerInput?.focus?.();
      return;
    }

    if (sp.fetchCtrl) {
      try { sp.fetchCtrl.abort(); } catch {}
      sp.fetchCtrl = null;
    }
    sp.pickerOpen = false;
    if (elSplitPicker) elSplitPicker.hidden = true;
    sp.path = path;
    const fMeta = filesByPath.get(path);
    sp.label = opts.label || (fMeta && fMeta.name) || path.split('/').pop() || path;
    sp.splitLabel = opts.splitLabel ? String(opts.splitLabel) : '';
    sp.lang = detectLang(fMeta && fMeta.l, fMeta && fMeta.kind, path);
    sp.kind = (fMeta && fMeta.kind) || '';
    sp.etag = '';
    sp.lines = [];
    sp.startLine = 1;
    sp.endLine = 0;
    sp.totalLines = (fMeta && fMeta.loc) || 0;
    sp.hlStart = Math.max(0, Math.floor(Number(opts.line || opts.splitLine) || 0));
    sp.offlineExcerpt = null;
    sp.offlineSummary = false;
    sp.error = null;
    sp.loading = false;
    renderSplitHeader();

    if (isLiveSource()) {
      const coversSplitLine = (entry) => Boolean(entry)
        && (sp.hlStart
          ? (sp.hlStart >= entry.startLine && sp.hlStart <= entry.endLine)
          : entry.startLine === 1);
      const fullCached = cacheGet(path);
      const cached = coversSplitLine(fullCached) ? fullCached : splitCacheGet(path);
      if (coversSplitLine(cached)) {
        applySplitPayload(cached, sp.hlStart, { preserveLabel: Boolean(opts.label) });
        return;
      }
      if (typeof fetch === 'function') {
        const ctrl = new AbortController();
        sp.fetchCtrl = ctrl;
        sp.loading = true;
        renderSplitViewport();
        const reqOpts = sp.hlStart > 0 ? { line: sp.hlStart, outline: false } : { start: 1, end: 2000, outline: false };
        apiFetchSource(path, reqOpts, ctrl.signal).then((data) => {
          if (sp.fetchCtrl !== ctrl || !sp.open) return;
          splitCacheSet(path, data);
          applySplitPayload(data, sp.hlStart, { preserveLabel: Boolean(opts.label) });
        }).catch((err) => {
          if (sp.fetchCtrl !== ctrl || !sp.open) return;
          if (err && err.name === 'AbortError') return;
          sp.loading = false;
          sp.error = err;
          renderSplitViewport();
        });
        return;
      }
    }

    const ex = findEmbeddedExcerpt(path, opts);
    if (ex) {
      sp.offlineExcerpt = ex;
      sp.lines = ex.text.split(/\r\n|\n|\r/);
      sp.startLine = ex.startLine;
      sp.endLine = ex.startLine + sp.lines.length - 1;
      sp.isFixedCobol = sp.lang === 'COBOL' ? detectFixedCobolFile(sp.lines) : false;
    } else {
      sp.offlineSummary = true;
    }
    renderSplitViewport();
    announce(`Opened ${sp.label} in split view`);
  }

  function closeSplit() {
    const sp = state.split;
    if (sp.fetchCtrl) {
      try { sp.fetchCtrl.abort(); } catch {}
      sp.fetchCtrl = null;
    }
    sp.open = false;
    sp.pickerOpen = false;
    sp.splitLabel = '';
    if (elSplitPane) elSplitPane.hidden = true;
    if (elSplitPicker) elSplitPicker.hidden = true;
    if (elSplitBadge) {
      elSplitBadge.hidden = true;
      elSplitBadge.textContent = '';
    }
    drawer.classList.remove('has-split');
    $a('split')?.setAttribute('aria-pressed', 'false');
    if (state.contract.active) {
      clearContractState(false);
    }
    syncShellLayout();
  }

  function toggleSplit() {
    if (state.split.open) closeSplit();
    else openSplit('');
  }

  function swapSplitWithPrimary() {
    const sp = state.split;
    if (!sp.open || !sp.path || !state.path || sp.path === state.path) return;
    const oldPrimary = state.path;
    const oldPrimaryLine = state.selStart || state.hlStart || 1;
    const oldSplit = sp.path;
    const oldSplitLine = sp.hlStart || 1;
    const wasContract = state.contract.active;
    if (wasContract) {
      const c = state.contract;
      const nextLeft = { path: c.rightPath, name: c.rightName, line: c.rightLine || oldSplitLine, label: c.rightLabel };
      const nextRight = { path: c.leftPath, name: c.leftName, line: c.leftLine || oldPrimaryLine, label: c.leftLabel };
      c.leftPath = nextLeft.path;
      c.leftName = nextLeft.name;
      c.leftLine = nextLeft.line;
      c.leftLabel = nextLeft.label;
      c.rightPath = nextRight.path;
      c.rightName = nextRight.name;
      c.rightLine = nextRight.line;
      c.rightLabel = nextRight.label;
      open(oldSplit, { line: oldSplitLine }, { preserveContract: true });
      openSplit(oldPrimary, { line: oldPrimaryLine, splitLabel: c.rightLabel });
      renderContractBar();
      return;
    }
    open(oldSplit, { line: oldSplitLine });
    openSplit(oldPrimary, { line: oldPrimaryLine });
  }

  // ---------- Dual-Pane Contract View (ZL_OPEN_CONTRACT) ----------
  function inferContractKind(leftPath, rightPath, spec) {
    const explicit = String((spec && spec.kind) || '').trim().toLowerCase();
    if (explicit === 'call' || explicit === 'jcl' || explicit === 'data' || explicit === 'copy') return explicit;
    ensureFileIndex();
    const lf = filesByPath.get(leftPath);
    const rf = filesByPath.get(rightPath);
    const lLang = detectLang(lf && lf.l, lf && lf.kind, leftPath);
    const rLang = detectLang(rf && rf.l, rf && rf.kind, rightPath);
    if (lLang === 'JCL' && rLang !== 'JCL') return 'jcl';
    const rKind = String((rf && rf.kind) || '').toLowerCase();
    if (rKind === 'copybook' || /\.(?:cpy|copy|inc)$/i.test(rightPath)) return 'copy';
    const target = String((spec && spec.target) || '').trim().toUpperCase();
    if (target) {
      const G = getGraph();
      const lCode = (G.code && G.code[leftPath]) || {};
      const inData = (lCode.data || []).some((d) => String(Array.isArray(d) ? d[0] : (d.name || '')).toUpperCase() === target);
      if (inData) return 'data';
    }
    return 'call';
  }

  function resolveClientContract(leftPath, rightPath, spec = {}) {
    ensureFileIndex();
    const G = getGraph();
    const lf = filesByPath.get(leftPath);
    const rf = filesByPath.get(rightPath);
    const leftName = String(spec.leftName || (lf && lf.name) || leftPath.split('/').pop() || leftPath);
    const rightName = String(spec.rightName || (rf && rf.name) || rightPath.split('/').pop() || rightPath);
    const leftLang = detectLang(lf && lf.l, lf && lf.kind, leftPath);
    const rightLang = detectLang(rf && rf.l, rf && rf.kind, rightPath);
    const kind = inferContractKind(leftPath, rightPath, spec);
    const target = String(spec.target || rightName || '').trim();
    const targetUp = target.toUpperCase();
    const rightNameUp = rightName.toUpperCase();

    let leftLine = Math.max(0, Math.floor(Number(spec.leftLine) || 0));
    let rightLine = Math.max(0, Math.floor(Number(spec.rightLine) || 0));

    const lCode = (G.code && G.code[leftPath]) || {};
    const rCode = (G.code && G.code[rightPath]) || {};

    if (!leftLine) {
      if (kind === 'copy') {
        const hit = (lCode.copies || []).find((c) => {
          const p = normalizePath(Array.isArray(c) ? (c[2] || '') : (c.path || ''));
          const n = String(Array.isArray(c) ? c[0] : (c.name || '')).toUpperCase();
          return p === rightPath || n === targetUp || n === rightNameUp;
        });
        if (hit && Array.isArray(hit[1]) && hit[1][0]) leftLine = Number(hit[1][0]) || 0;
      } else if (kind === 'data') {
        const hit = (lCode.data || []).find((d) => String(Array.isArray(d) ? d[0] : (d.name || '')).toUpperCase() === targetUp);
        if (hit && Array.isArray(hit[3]) && hit[3][0]) leftLine = Number(hit[3][0]) || 0;
      } else {
        const hit = (lCode.calls || []).find((c) => {
          const p = normalizePath(Array.isArray(c) ? (c[2] || '') : (c.path || ''));
          const n = String(Array.isArray(c) ? c[0] : (c.name || '')).toUpperCase();
          return p === rightPath || n === targetUp || n === rightNameUp;
        });
        if (hit && Array.isArray(hit[1]) && hit[1][0]) leftLine = Number(hit[1][0]) || 0;
      }
    }

    if (!rightLine) {
      if (kind === 'data') {
        const hit = (rCode.data || []).find((d) => String(Array.isArray(d) ? d[0] : (d.name || '')).toUpperCase() === targetUp);
        if (hit && Array.isArray(hit[3]) && hit[3][0]) rightLine = Number(hit[3][0]) || 0;
      }
      if (!rightLine && rf && Array.isArray(rf.s) && rf.s.length) {
        const firstSymLine = Number(rf.s[0][2]) || 0;
        if (firstSymLine > 0) rightLine = firstSymLine;
      }
    }

    if (!leftLine) leftLine = 1;
    if (!rightLine) rightLine = 1;

    let defaultTitle = `${leftName} ↔ ${rightName}`;
    let defaultLeftLabel = `${leftName} L${leftLine}`;
    let defaultRightLabel = `${rightName} L${rightLine}`;
    if (kind === 'call') {
      defaultTitle = `CALL '${target || rightName}' ↔ PROCEDURE DIVISION`;
      defaultLeftLabel = `CALL '${target || rightName}'`;
      defaultRightLabel = 'Entry / PROCEDURE DIVISION';
    } else if (kind === 'jcl') {
      defaultTitle = `JCL ${leftName} ↔ ${target && targetUp !== rightNameUp ? `DD ${target}` : rightName}`;
      defaultLeftLabel = target && targetUp !== rightNameUp ? `DD ${target}` : `EXEC ${rightName}`;
      defaultRightLabel = target && targetUp !== rightNameUp ? `ASSIGN ${target}` : rightName;
    } else if (kind === 'copy') {
      defaultTitle = `COPY ${target || rightName} ↔ ${rightName}`;
      defaultLeftLabel = `COPY ${target || rightName}`;
      defaultRightLabel = `${rightName} layout`;
    } else if (kind === 'data') {
      defaultTitle = `${target || 'DATA'}: ${leftName} ↔ ${rightName}`;
      defaultLeftLabel = `${leftName} (${target || 'WRITE'})`;
      defaultRightLabel = `${rightName} (${target || 'READ'})`;
    }

    return {
      kind,
      title: String(spec.title || defaultTitle),
      summary: String(spec.summary || ''),
      target,
      left: {
        path: leftPath,
        name: leftName,
        language: leftLang,
        line: leftLine,
        label: String(spec.leftLabel || defaultLeftLabel),
      },
      right: {
        path: rightPath,
        name: rightName,
        language: rightLang,
        line: rightLine,
        label: String(spec.rightLabel || defaultRightLabel),
      },
    };
  }

  function renderContractBar() {
    if (!elContractBar) return;
    const c = state.contract;
    if (!c.active) {
      elContractBar.hidden = true;
      elContractBar.innerHTML = '';
      return;
    }
    elContractBar.hidden = false;
    const titleText = c.loading ? `Resolving contract · ${c.title || ''}` : (c.title || `${c.leftName} ↔ ${c.rightName}`);
    const leftBadge = `${c.leftName}${c.leftLine > 0 ? ` L${c.leftLine}` : ''}`;
    const rightBadge = `${c.rightName}${c.rightLine > 0 ? ` L${c.rightLine}` : ''}`;
    elContractBar.innerHTML = `<div class="zl-cv-contract-main">`
      + `<span class="zl-cv-contract-tag">${ICO.contract}<span>Contract</span></span>`
      + `<span class="zl-cv-contract-title" title="${hk(titleText)}">${h(titleText)}</span>`
      + `<span class="zl-cv-contract-anchors">`
      + `<button type="button" class="zl-cv-contract-anchor" data-act="contract-focus-left" title="Focus left anchor (${hk(c.leftLabel || leftBadge)})">${h(leftBadge)}</button>`
      + `<span class="zl-cv-contract-link" aria-hidden="true">↔</span>`
      + `<button type="button" class="zl-cv-contract-anchor" data-act="contract-focus-right" title="Focus right anchor (${hk(c.rightLabel || rightBadge)})">${h(rightBadge)}</button>`
      + `</span>`
      + `</div>`
      + `<div class="zl-cv-contract-acts">`
      + `<button type="button" class="zl-cv-btn" data-act="contract-swap" title="Swap left and right panes" aria-label="Swap panes">${ICO.swap}<span>Swap panes</span></button>`
      + `<button type="button" class="zl-cv-btn" data-act="contract-exit" title="Exit contract view" aria-label="Exit contract">${ICO.close}<span>Exit contract</span></button>`
      + `</div>`;
  }

  function clearContractState(closeSplitToo) {
    if (state.contractCtrl) {
      try { state.contractCtrl.abort(); } catch {}
      state.contractCtrl = null;
    }
    state.contract = {
      active: false,
      loading: false,
      kind: '',
      title: '',
      summary: '',
      target: '',
      leftPath: '',
      leftName: '',
      leftLine: 0,
      leftLabel: '',
      rightPath: '',
      rightName: '',
      rightLine: 0,
      rightLabel: '',
    };
    renderContractBar();
    if (closeSplitToo && state.split.open) {
      closeSplit();
    }
  }

  function applyContractResolution(resolved, spec) {
    const left = resolved.left || {};
    const right = resolved.right || {};
    const leftPath = normalizePath(left.path || spec.leftPath || '');
    const rightPath = normalizePath(right.path || spec.rightPath || '');
    const leftLine = Math.max(1, Math.floor(Number(spec.leftLine || left.line) || 1));
    const rightLine = Math.max(1, Math.floor(Number(spec.rightLine || right.line) || 1));
    const leftName = String(left.name || leftPath.split('/').pop() || leftPath);
    const rightName = String(right.name || rightPath.split('/').pop() || rightPath);
    const leftLabel = String(spec.leftLabel || left.label || `${leftName} L${leftLine}`);
    const rightLabel = String(spec.rightLabel || right.label || `${rightName} L${rightLine}`);

    state.contract = {
      active: true,
      loading: false,
      kind: String(resolved.kind || spec.kind || 'call'),
      title: String(spec.title || resolved.title || `${leftName} ↔ ${rightName}`),
      summary: String(resolved.summary || ''),
      target: String(resolved.target || spec.target || ''),
      leftPath,
      leftName,
      leftLine,
      leftLabel,
      rightPath,
      rightName,
      rightLine,
      rightLabel,
    };

    open(leftPath, {
      line: leftLine,
      label: leftName,
      triggerEl: spec.triggerEl || null,
      embeddedText: spec.leftEmbeddedText,
      embeddedLine: spec.leftEmbeddedLine,
    }, { preserveContract: true });

    openSplit(rightPath, {
      line: rightLine,
      label: rightName,
      splitLabel: rightLabel,
      embeddedText: spec.rightEmbeddedText,
      embeddedLine: spec.rightEmbeddedLine,
    });

    renderContractBar();
    announce(`Opened contract view: ${state.contract.title}`);
  }

  function openContract(spec = {}) {
    ensureFileIndex();
    const leftPath = normalizePath(spec.leftPath || '');
    const rightPath = normalizePath(spec.rightPath || '');
    if (!leftPath && !rightPath) return Promise.resolve(null);
    if (!rightPath) {
      open(leftPath, {
        line: Number(spec.leftLine) || 0,
        label: spec.leftLabel || '',
        context: spec.title || '',
        triggerEl: spec.triggerEl || null,
      });
      return Promise.resolve(null);
    }
    if (!leftPath) {
      open(rightPath, {
        line: Number(spec.rightLine) || 0,
        label: spec.rightLabel || '',
        context: spec.title || '',
        triggerEl: spec.triggerEl || null,
      });
      return Promise.resolve(null);
    }

    if (state.contractCtrl) {
      try { state.contractCtrl.abort(); } catch {}
      state.contractCtrl = null;
    }

    const fallback = resolveClientContract(leftPath, rightPath, spec);
    const needsServer = isSourceContractEnabled()
      && (!Number(spec.leftLine) || !Number(spec.rightLine))
      && typeof fetch === 'function';

    if (!needsServer) {
      applyContractResolution(fallback, spec);
      return Promise.resolve(fallback);
    }

    // Show contract banner immediately while resolving exact anchors from server
    if (spec.triggerEl && spec.triggerEl.focus) {
      state.prevFocus = spec.triggerEl;
    } else if (!state.open && document.activeElement && !drawer.contains(document.activeElement)) {
      state.prevFocus = document.activeElement;
    }
    const ctrl = new AbortController();
    state.contractCtrl = ctrl;
    state.contract = {
      active: true,
      loading: true,
      kind: fallback.kind,
      title: fallback.title,
      summary: fallback.summary,
      target: fallback.target,
      leftPath: fallback.left.path,
      leftName: fallback.left.name,
      leftLine: fallback.left.line,
      leftLabel: fallback.left.label,
      rightPath: fallback.right.path,
      rightName: fallback.right.name,
      rightLine: fallback.right.line,
      rightLabel: fallback.right.label,
    };
    if (!state.open) {
      state.open = true;
      drawer.hidden = false;
      applyLayout();
    }
    renderContractBar();

    const rawKind = String(spec.kind || 'auto').trim().toLowerCase();
    const validKind = (k) => k === 'auto' || k === 'call' || k === 'jcl' || k === 'data' || k === 'copy';
    const kindParam = validKind(rawKind) ? rawKind : (validKind(fallback.kind) ? fallback.kind : 'auto');
    let url = '/api/source/contract?left=' + encodeURIComponent(leftPath)
      + '&right=' + encodeURIComponent(rightPath)
      + '&kind=' + encodeURIComponent(kindParam);
    if (spec.target) url += '&target=' + encodeURIComponent(String(spec.target));

    return fetch(url, {
      headers: { 'X-Floorplan-Token': String(window.FLOORPLAN_SERVER?.token || '') },
      signal: ctrl.signal,
    }).then((resp) => {
      if (!resp || !resp.ok) throw new Error(`HTTP ${resp ? resp.status : 0}`);
      return resp.json();
    }).then((data) => {
      if (state.contractCtrl !== ctrl) return null;
      state.contractCtrl = null;
      if (!data || !data.left || !data.right) {
        applyContractResolution(fallback, spec);
        return fallback;
      }
      applyContractResolution(data, spec);
      return data;
    }).catch((err) => {
      if (state.contractCtrl !== ctrl) return null;
      state.contractCtrl = null;
      if (err && err.name === 'AbortError') return null;
      applyContractResolution(fallback, spec);
      return fallback;
    });
  }

  // ---------- Bidirectional Diagram <-> Code Sync ----------
  let lastCodeSyncKey = '';
  let codeSyncHoverTimer = 0;

  function parseLineSyncTarget(rawLine, lang, currentPath, isFixed, lineNo) {
    const raw = String(rawLine ?? '');
    if (!raw || !currentPath) return null;
    ensureFileIndex();
    const G = getGraph();
    const clean = lang === 'COBOL'
      ? extractCobolCodeArea(raw, Boolean(isFixed))
      : maskCommentsForXref(raw, lang);

    if (clean && clean.trim()) {
      // 1. COPY / INCLUDE
      const mCopy = lang === 'COBOL'
        ? (clean.match(/\bCOPY\s+(['"]?)([A-Za-z0-9$@#_-]+)\1/i) || clean.match(/\bEXEC\s+SQL\s+INCLUDE\s+(['"]?)([A-Za-z0-9$@#_-]+)\1/i))
        : (lang === 'PL/I'
          ? (clean.match(/%\s*INCLUDE\s+(['"]?)([A-Za-z0-9$@#_-]+)\1/i) || clean.match(/\bEXEC\s+SQL\s+INCLUDE\s+(['"]?)([A-Za-z0-9$@#_-]+)\1/i))
          : (lang === 'HLASM' ? clean.match(/\bCOPY\s+(['"]?)([A-Za-z0-9$@#_-]+)\1/i) : null));
      if (mCopy && mCopy[2]) {
        const sym = mCopy[2].toUpperCase();
        const tgt = resolveXrefTarget(sym, 'copybook', currentPath);
        return { kind: 'copy', target: sym, targetPath: tgt ? tgt.p : '', storeName: '' };
      }

      // 2. EXEC CICS (LINK/XCTL, MAP/MAPSET, FILE/DATASET, TRANSID)
      if (/\bEXEC\s+CICS\b/i.test(clean)) {
        const mProg = clean.match(/\bPROGRAM\s*\(\s*(['"]?)([A-Za-z0-9$@#_-]+)\1\s*\)/i);
        if (mProg && mProg[2]) {
          const sym = mProg[2].toUpperCase();
          const tgt = resolveXrefTarget(sym, 'program', currentPath);
          return { kind: 'call', target: sym, targetPath: tgt ? tgt.p : '', storeName: '' };
        }
        const mMapset = clean.match(/\bMAPSET\s*\(\s*(['"]?)([A-Za-z0-9$@#_-]+)\1\s*\)/i);
        const mMap = clean.match(/\bMAP\s*\(\s*(['"]?)([A-Za-z0-9$@#_-]+)\1\s*\)/i);
        if ((mMapset && mMapset[2]) || (mMap && mMap[2])) {
          const sym = String((mMapset && mMapset[2]) || (mMap && mMap[2])).toUpperCase();
          const tgt = resolveXrefTarget(sym, 'bms', currentPath);
          return { kind: 'screen', target: sym, targetPath: tgt ? tgt.p : '', storeName: '' };
        }
        const mFile = clean.match(/\b(?:FILE|DATASET)\s*\(\s*(['"]?)([A-Za-z0-9$@#_.-]+)\1\s*\)/i);
        if (mFile && mFile[2]) {
          const store = mFile[2].toUpperCase();
          return { kind: 'data', target: store, targetPath: findDataLayoutPath(store, G), storeName: store };
        }
        const mTran = clean.match(/\bTRANSID\s*\(\s*(['"]?)([A-Za-z0-9$@#_-]+)\1\s*\)/i);
        if (mTran && mTran[2]) {
          return { kind: 'screen', target: mTran[2].toUpperCase(), targetPath: '', storeName: '' };
        }
      }

      // 3. CALL statement
      if (lang === 'COBOL' || lang === 'PL/I' || lang === 'HLASM') {
        const mCall = lang === 'COBOL'
          ? clean.match(/\bCALL\s+(['"])([A-Za-z0-9$@#_-]+)\1/i)
          : clean.match(/\bCALL\s+(['"]?)([A-Za-z$@#][A-Za-z0-9$@#_-]*)\1/i);
        if (mCall && mCall[2]) {
          const sym = mCall[2].toUpperCase();
          const tgt = resolveXrefTarget(sym, 'program', currentPath);
          return { kind: 'call', target: sym, targetPath: tgt ? tgt.p : '', storeName: '' };
        }
      }

      // 4. EXEC SQL table access (single-line and unambiguous SQL DML body lines)
      const extractSqlTable = (txt) => {
        const mTbl = String(txt || '').match(/\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM|MERGE\s+INTO|FROM)\s+([A-Za-z0-9_.$#-]+)/i);
        if (mTbl && mTbl[1] && !/^(?:SELECT|SET|WHERE|VALUES|INTO|FROM|TABLE|CURSOR|OF)$/i.test(mTbl[1])) {
          return mTbl[1].toUpperCase();
        }
        return '';
      };
      if (/\bEXEC\s+SQL\b/i.test(clean)) {
        const tbl = extractSqlTable(clean);
        if (tbl) {
          return { kind: 'sql', target: tbl, targetPath: findDataLayoutPath(tbl, G), storeName: tbl };
        }
      } else if (lang === 'COBOL' || lang === 'PL/I') {
        const mDml = clean.match(/\b(?:INSERT\s+INTO|DELETE\s+FROM|MERGE\s+INTO)\s+([A-Za-z0-9_.$#-]+)/i);
        if (mDml && mDml[1] && !/^(?:SELECT|SET|WHERE|VALUES|INTO|FROM|TABLE)$/i.test(mDml[1])) {
          const tbl = mDml[1].toUpperCase();
          return { kind: 'sql', target: tbl, targetPath: findDataLayoutPath(tbl, G), storeName: tbl };
        }
      }

      // 5. COBOL SELECT ... ASSIGN TO <DD>
      if (lang === 'COBOL' && /\bASSIGN\b/i.test(clean)) {
        const mAsg = clean.match(/\bASSIGN\s+(?:TO\s+)?(['"]?)([A-Za-z0-9$@#_.-]+)\1/i);
        if (mAsg && mAsg[2]) {
          let dd = mAsg[2].replace(/\.$/, '').toUpperCase();
          const dashParts = dd.split('-');
          if (dashParts.length >= 3 && (dashParts[0] === 'UT' || dashParts[0] === 'DA' || dashParts[0] === 'UR')) {
            dd = dashParts.slice(2).join('-');
          } else if (dashParts.length >= 2 && (dashParts[0] === 'S' || dashParts[0] === 'AS')) {
            dd = dashParts.slice(1).join('-');
          }
          const binds = findJclBindingsForCobolDd(dd, currentPath);
          const firstBind = binds && binds[0];
          const storeName = (firstBind && firstBind.dsn) || dd;
          const targetPath = (firstBind && firstBind.jclPath) || findDataLayoutPath(storeName, G);
          return { kind: 'data', target: dd, targetPath, storeName };
        }
      }

      // 6. JCL EXEC PGM= / PROC= / DD
      if (lang === 'JCL') {
        const mPgm = clean.match(/\bPGM=([A-Za-z0-9$@#_-]+)/i);
        if (mPgm && mPgm[1]) {
          const sym = mPgm[1].toUpperCase();
          const tgt = resolveXrefTarget(sym, 'program', currentPath);
          return { kind: 'jcl', target: sym, targetPath: tgt ? tgt.p : '', storeName: '' };
        }
        const mProc = clean.match(/\bPROC=([A-Za-z0-9$@#_-]+)/i);
        if (mProc && mProc[1]) {
          const sym = mProc[1].toUpperCase();
          const tgt = resolveXrefTarget(sym, 'proc', currentPath);
          return { kind: 'jcl', target: sym, targetPath: tgt ? tgt.p : '', storeName: '' };
        }
        const mDd = clean.match(/^\/\/([A-Za-z$@#][A-Za-z0-9$@#.-]*)\s+DD\b/i);
        if (mDd && mDd[1]) {
          const dd = mDd[1].toUpperCase();
          const mDsn = clean.match(/\b(?:DSN|DSNAME)=([A-Za-z0-9$@#_.&()-]+)/i);
          const dsn = mDsn && mDsn[1] ? mDsn[1].replace(/[),]+$/, '').toUpperCase() : '';
          if (dsn) {
            return { kind: 'data', target: dd, targetPath: findDataLayoutPath(dsn, G), storeName: dsn };
          }
          return { kind: 'jcl', target: dd, targetPath: '', storeName: '' };
        }
      }
    }

    // Multi-line EXEC SQL ... END-EXEC block resolution for loaded COBOL / PL/I files
    const ln = Number(lineNo) || 0;
    if (ln > 0 && (lang === 'COBOL' || lang === 'PL/I') && state.path === currentPath && state.lines.length) {
      const idx = ln - state.startLine;
      if (idx >= 0 && idx < state.lines.length) {
        const cleanAt = (i) => (lang === 'COBOL'
          ? extractCobolCodeArea(state.lines[i], Boolean(isFixed))
          : maskCommentsForXref(state.lines[i], lang));
        const endRe = lang === 'PL/I' ? /(?:\bEND-EXEC\b|;)/i : /\bEND-EXEC\b/i;
        let execIdx = -1;
        const minIdx = Math.max(0, idx - 40);
        for (let j = idx; j >= minIdx; j--) {
          const cl = cleanAt(j);
          if (j < idx && endRe.test(cl) && !/\bEXEC\s+SQL\b/i.test(cl)) break;
          if (/\bEXEC\s+SQL\b/i.test(cl)) {
            execIdx = j;
            break;
          }
        }
        if (execIdx >= 0) {
          const maxIdx = Math.min(state.lines.length - 1, execIdx + 40);
          const chunks = [];
          let endIdx = maxIdx;
          for (let j = execIdx; j <= maxIdx; j++) {
            const cl = cleanAt(j);
            chunks.push(cl);
            if (endRe.test(cl)) {
              endIdx = j;
              break;
            }
          }
          if (idx <= endIdx) {
            const blockStartLine = state.startLine + execIdx;
            const blockEndLine = state.startLine + endIdx;
            const a = state.analysis;
            if (a && Array.isArray(a.sqlOps)) {
              const hit = a.sqlOps.find((op) => {
                const opLn = Number(op && op.line) || 0;
                return opLn >= blockStartLine && opLn <= blockEndLine && op.table;
              });
              if (hit) {
                const tbl = String(hit.table).toUpperCase();
                return { kind: 'sql', target: tbl, targetPath: findDataLayoutPath(tbl, G), storeName: tbl };
              }
            }
            const blockText = chunks.join(' ');
            const mBlockTbl = blockText.match(/\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM|MERGE\s+INTO|FROM)\s+([A-Za-z0-9_.$#-]+)/i);
            if (mBlockTbl && mBlockTbl[1] && !/^(?:SELECT|SET|WHERE|VALUES|INTO|FROM|TABLE|CURSOR|OF)$/i.test(mBlockTbl[1])) {
              const tbl = mBlockTbl[1].toUpperCase();
              return { kind: 'sql', target: tbl, targetPath: findDataLayoutPath(tbl, G), storeName: tbl };
            }
          }
        }
      }
    }

    // Fallback: check indexed G.code / state.analysis entries pinned to lineNo (multi-line SQL/CALL/DATA)
    if (ln > 0) {
      const a = state.path === currentPath ? state.analysis : null;
      if (a && Array.isArray(a.sqlOps)) {
        const hit = a.sqlOps.find((op) => Number(op && op.line) === ln && op.table);
        if (hit) {
          const tbl = String(hit.table).toUpperCase();
          return { kind: 'sql', target: tbl, targetPath: findDataLayoutPath(tbl, G), storeName: tbl };
        }
      }
      const code = (G.code && G.code[currentPath]) || {};
      for (const c of Array.isArray(code.calls) ? code.calls : []) {
        if (Array.isArray(c) && Array.isArray(c[1]) && c[1].includes(ln)) {
          const sym = String(c[0] || '').toUpperCase();
          const tp = normalizePath(c[2] || '') || (resolveXrefTarget(sym, 'program', currentPath)?.p || '');
          return { kind: 'call', target: sym, targetPath: tp, storeName: '' };
        }
      }
      for (const c of Array.isArray(code.copies) ? code.copies : []) {
        if (Array.isArray(c) && Array.isArray(c[1]) && c[1].includes(ln)) {
          const sym = String(c[0] || '').toUpperCase();
          const tp = normalizePath(c[2] || '') || (resolveXrefTarget(sym, 'copybook', currentPath)?.p || '');
          return { kind: 'copy', target: sym, targetPath: tp, storeName: '' };
        }
      }
      for (const d of Array.isArray(code.data) ? code.data : []) {
        if (Array.isArray(d) && Array.isArray(d[3]) && d[3].includes(ln)) {
          const storeName = String(d[0] || '').toUpperCase();
          const dKind = /table|sql|db2/i.test(String(d[1] || '')) ? 'sql' : 'data';
          return { kind: dKind, target: storeName, targetPath: findDataLayoutPath(storeName, G), storeName };
        }
      }
    }

    return null;
  }

  function dispatchCodeSyncEvent(detail) {
    if (typeof window.dispatchEvent !== 'function') return;
    const ev = typeof CustomEvent === 'function'
      ? new CustomEvent('zl-code-sync', { detail })
      : { type: 'zl-code-sync', detail };
    try { window.dispatchEvent(ev); } catch {}
  }

  function emitCodeSync(detail) {
    const payload = {
      active: Boolean(detail && detail.active),
      sourcePath: String((detail && detail.sourcePath) || state.path || ''),
      line: Number(detail && detail.line) || 0,
      kind: String((detail && detail.kind) || ''),
      target: String((detail && detail.target) || ''),
      targetPath: String((detail && detail.targetPath) || ''),
      storeName: String((detail && detail.storeName) || ''),
    };
    const key = payload.active
      ? `${payload.sourcePath}:${payload.line}:${payload.kind}:${payload.target}:${payload.targetPath}:${payload.storeName}`
      : 'inactive';
    if (key === lastCodeSyncKey) return;
    lastCodeSyncKey = key;
    dispatchCodeSyncEvent(payload);
  }

  function clearCodeSync() {
    clearTimeout(codeSyncHoverTimer);
    codeSyncHoverTimer = 0;
    if (lastCodeSyncKey && lastCodeSyncKey !== 'inactive') {
      emitCodeSync({ active: false, sourcePath: state.path || '' });
    }
  }

  function pathStemUpper(p) {
    const norm = normalizePath(p || '');
    if (!norm) return '';
    const base = norm.split('/').pop() || norm;
    const dot = base.lastIndexOf('.');
    return (dot > 0 ? base.slice(0, dot) : base).toUpperCase();
  }

  function escapeRegexLiteral(s) {
    return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }

  function findSyncMatchedLines(panePath, lines, startLine, lang, isFixed, detail) {
    const matched = new Set();
    if (!detail || !detail.active || !panePath || !Array.isArray(lines) || !lines.length) return matched;
    const normPane = normalizePath(panePath);
    const fromPath = normalizePath(detail.fromPath || '');
    const toPath = normalizePath(detail.toPath || '');
    const singlePath = normalizePath(detail.path || '');
    const targetUp = String(detail.target || '').trim().toUpperCase();
    const storeUp = String(detail.storeName || '').trim().toUpperCase();

    // 1. Exact line numbers from G.code[panePath]
    const G = getGraph();
    const code = (G.code && G.code[normPane]) || {};
    for (const c of Array.isArray(code.calls) ? code.calls : []) {
      const nameUp = String(Array.isArray(c) ? c[0] : (c.name || '')).toUpperCase();
      const cp = normalizePath(Array.isArray(c) ? (c[2] || '') : (c.path || ''));
      const hit = (toPath && cp === toPath)
        || (singlePath && singlePath !== normPane && cp === singlePath)
        || (targetUp && nameUp === targetUp);
      if (hit && Array.isArray(c[1])) {
        c[1].forEach((n) => { if (Number(n) > 0) matched.add(Number(n)); });
      }
    }
    for (const c of Array.isArray(code.copies) ? code.copies : []) {
      const nameUp = String(Array.isArray(c) ? c[0] : (c.name || '')).toUpperCase();
      const cp = normalizePath(Array.isArray(c) ? (c[2] || '') : (c.path || ''));
      const hit = (toPath && cp === toPath)
        || (singlePath && singlePath !== normPane && cp === singlePath)
        || (targetUp && nameUp === targetUp);
      if (hit && Array.isArray(c[1])) {
        c[1].forEach((n) => { if (Number(n) > 0) matched.add(Number(n)); });
      }
    }
    for (const d of Array.isArray(code.data) ? code.data : []) {
      const dUp = String(Array.isArray(d) ? d[0] : (d.name || '')).toUpperCase();
      if ((storeUp && dUp === storeUp) || (targetUp && dUp === targetUp)) {
        if (Array.isArray(d[3])) {
          d[3].forEach((n) => { if (Number(n) > 0) matched.add(Number(n)); });
        }
      }
    }

    // 2. Token match across loaded non-comment lines
    const tokens = new Set();
    if (targetUp && targetUp.length >= 2) tokens.add(targetUp);
    if (storeUp && storeUp.length >= 2) tokens.add(storeUp);
    if (toPath && toPath !== normPane) {
      const st = pathStemUpper(toPath);
      if (st.length >= 2) tokens.add(st);
    }
    if (fromPath && fromPath !== normPane) {
      const st = pathStemUpper(fromPath);
      if (st.length >= 2) tokens.add(st);
    }
    if (singlePath && singlePath !== normPane) {
      const st = pathStemUpper(singlePath);
      if (st.length >= 2) tokens.add(st);
    }

    if (tokens.size) {
      const regexes = [...tokens].map((t) => new RegExp(`(?<![A-Za-z0-9_$@#-])${escapeRegexLiteral(t)}(?![A-Za-z0-9_$@#-])`, 'i'));
      for (let i = 0; i < lines.length; i++) {
        const ln = startLine + i;
        if (matched.has(ln)) continue;
        const clean = lang === 'COBOL'
          ? extractCobolCodeArea(lines[i], Boolean(isFixed))
          : maskCommentsForXref(lines[i], lang);
        if (!clean || !clean.trim()) continue;
        if (regexes.some((re) => re.test(clean))) {
          matched.add(ln);
        }
      }
    }

    return matched;
  }

  function applySyncClassesToViewport(viewportEl, attrName, matchedSet) {
    if (!viewportEl) return 0;
    let count = 0;
    const rows = viewportEl.querySelectorAll ? viewportEl.querySelectorAll(`.zl-cv-row[${attrName}]`) : [];
    for (const row of rows) {
      const ln = Number(row.getAttribute ? row.getAttribute(attrName) : (row.dataset && (row.dataset.line || row.dataset.splitLine))) || 0;
      const isMatch = Boolean(matchedSet && matchedSet.has(ln));
      row.classList.toggle('is-sync-match', isMatch);
      if (isMatch) count += 1;
    }
    return count;
  }

  function highlightSyncTarget(detail) {
    const active = Boolean(detail && detail.active);
    state.diagramSync = active ? { ...detail } : null;
    if (!state.open || !active) {
      applySyncClassesToViewport(elViewport, 'data-line', null);
      applySyncClassesToViewport(elSplitViewport, 'data-split-line', null);
      return 0;
    }
    const primaryMatches = findSyncMatchedLines(
      state.path, state.lines, state.startLine, state.lang, state.isFixedCobol, detail
    );
    let total = applySyncClassesToViewport(elViewport, 'data-line', primaryMatches);
    if (state.split.open && state.split.lines.length) {
      const splitMatches = findSyncMatchedLines(
        state.split.path, state.split.lines, state.split.startLine, state.split.lang, state.split.isFixedCobol, detail
      );
      total += applySyncClassesToViewport(elSplitViewport, 'data-split-line', splitMatches);
    } else {
      applySyncClassesToViewport(elSplitViewport, 'data-split-line', null);
    }
    return total;
  }

  window.addEventListener('zl-diagram-sync', (ev) => {
    highlightSyncTarget(ev && ev.detail ? ev.detail : { active: false });
  });

  // ---------- Git Diff Async Fetch & Inline Removed Lines ----------
  async function fetchGitDiff(path) {
    if (state.gitCtrl) {
      try { state.gitCtrl.abort(); } catch {}
      state.gitCtrl = null;
    }
    if (!isSourceGitEnabled() || !path || typeof fetch !== 'function') {
      state.gitDiff = null;
      return;
    }
    const ctrl = new AbortController();
    state.gitCtrl = ctrl;
    const reqPath = path;
    try {
      const resp = await fetch('/api/source/git?path=' + encodeURIComponent(reqPath), {
        headers: { 'X-Floorplan-Token': String(window.FLOORPLAN_SERVER?.token || '') },
        signal: ctrl.signal,
      });
      if (!resp.ok) return;
      const data = await resp.json().catch(() => null);
      if (state.gitCtrl !== ctrl || state.path !== reqPath || !state.open || !data) return;
      state.gitDiff = data.available ? normalizeGitDiff(data) : null;
      renderHeader();
      if (state.lines.length) {
        const prevTop = elViewport.scrollTop;
        const prevLeft = elViewport.scrollLeft || 0;
        const visLine = getVisibleLine();
        renderCodeViewport(visLine);
        elViewport.scrollTop = prevTop;
        if (typeof elViewport.scrollLeft === 'number') elViewport.scrollLeft = prevLeft;
      }
    } catch (err) {
      if (err && err.name === 'AbortError') return;
    }
  }

  function buildRemovedLinesHtml(groups) {
    if (!groups || !groups.length) return '';
    const rows = [];
    for (const oldLines of groups) {
      for (const ln of oldLines) {
        rows.push(
          `<div class="zl-cv-diff-del-row">`
          + `<span class="zl-cv-git-bar is-del" aria-hidden="true"></span>`
          + `<span class="zl-cv-ln zl-cv-diff-ln" aria-hidden="true">−</span>`
          + `<span class="zl-cv-code">${escHtml(ln)}</span>`
          + `</div>`
        );
      }
    }
    return rows.length ? `<div class="zl-cv-diff-del-block" data-diff-del="1">${rows.join('')}</div>` : '';
  }

  // ---------- Workflow Bridges (Ask, Mock, Repo Search) ----------
  function findEnclosingParagraph(lineNo) {
    const target = Math.max(1, Number(lineNo) || 1);
    const paras = (state.analysis && Array.isArray(state.analysis.paragraphs) && state.analysis.paragraphs.length)
      ? state.analysis.paragraphs
      : (state.outline || []).filter((s) => s && /paragraph|section|function/i.test(String(s.kind || '')));
    let best = '';
    let bestLine = 0;
    for (const p of paras) {
      const ln = Number(p && p.line) || 0;
      if (ln > 0 && ln <= target && ln >= bestLine) {
        bestLine = ln;
        best = String(p.name || '');
      }
    }
    return best;
  }

  function triggerAskSelection() {
    if (!state.path) return;
    let startLine = state.startLine || 1;
    let endLine = Math.min(state.endLine || startLine, startLine + 29);
    if (state.selStart > 0) {
      startLine = Math.min(state.selStart, state.selEnd || state.selStart);
      endLine = Math.max(state.selStart, state.selEnd || state.selStart);
    } else if (state.hlStart > 0) {
      startLine = state.hlStart;
      endLine = state.hlEnd && state.hlEnd >= startLine ? state.hlEnd : startLine;
    }
    const paragraph = findEnclosingParagraph(startLine);
    let snippet = '';
    if (state.lines.length) {
      const sIdx = Math.max(0, startLine - state.startLine);
      const eIdx = Math.min(state.lines.length, Math.min(endLine - state.startLine + 1, sIdx + 40));
      if (eIdx > sIdx) snippet = state.lines.slice(sIdx, eIdx).join('\n');
    }
    const payload = {
      path: state.path,
      name: state.label,
      startLine,
      endLine,
      paragraph,
      snippet,
    };
    if (typeof window.ZL_ASK_CODE_SELECTION === 'function') {
      window.ZL_ASK_CODE_SELECTION(payload);
      return;
    }
    const ref = `${state.path}:${startLine}${endLine > startLine ? '-' + endLine : ''}`;
    copyText(ref).then(() => {
      SC.toast?.(`Ask unavailable — copied ${ref}`);
      announce(`Ask unavailable, copied ${ref}`);
    });
  }

  function triggerMockProgram(opts = {}) {
    if (!state.path) return;
    const line = Math.max(1, Number(opts.line) || state.selStart || state.hlStart || 1);
    const payload = {
      name: state.label,
      line,
      target: String(opts.target || ''),
      boundary: String(opts.boundary || ''),
    };
    if (typeof window.ZL_OPEN_MOCK_FOR_PROGRAM === 'function') {
      window.ZL_OPEN_MOCK_FOR_PROGRAM(state.path, payload);
      return;
    }
    const cmd = `lu mock init ${state.path}`;
    copyText(cmd).then(() => {
      SC.toast?.(`Copied "${cmd}"`);
      announce('Copied mock init command');
    });
  }

  function getSelectedOrFindQuery() {
    try {
      if (typeof window.getSelection === 'function') {
        const sel = String(window.getSelection()?.toString() || '').trim();
        if (sel && !sel.includes('\n') && sel.length <= 100) return sel;
      }
    } catch {}
    return state.findQuery || '';
  }

  function triggerRepoSearch(triggerEl) {
    const q = getSelectedOrFindQuery();
    if (typeof window.ZL_OPEN_CODE_SEARCH === 'function') {
      window.ZL_OPEN_CODE_SEARCH(q, { triggerEl: triggerEl || null });
      return;
    }
    openFind(q);
    SC.toast?.('Workspace search unavailable — opened in-file find');
  }

  // ---------- Header, Footer, Context & Outline/Relations Rendering ----------
  function renderHeader() {
    const p = state.path || '';
    const slash = p.lastIndexOf('/');
    const dir = slash >= 0 ? p.slice(0, slash + 1) : '';
    const base = slash >= 0 ? p.slice(slash + 1) : (state.label || p);
    drawer.setAttribute('aria-label', state.label ? `Source code viewer: ${state.label}` : 'Source code viewer');
    elCrumb.title = `${p} — click or Ctrl+P to switch files`;
    elCrumb.innerHTML = `${dir ? `<span class="zl-cv-crumb-dir">${h(dir)}</span>` : ''}<span class="zl-cv-crumb-name">${h(base)}</span><span class="zl-cv-crumb-chev" aria-hidden="true">${ICO.chevDown}</span>`;

    const badges = [];
    if (state.lang && state.lang !== 'TEXT') badges.push(`<span class="zl-cv-badge is-lang">${h(state.lang)}</span>`);
    if (state.kind) badges.push(`<span class="zl-cv-badge">${h(state.kind)}</span>`);
    if (state.inMap === false) {
      badges.push(`<span class="zl-cv-badge is-outside" title="Repository file not indexed in the Floorplan map">Outside map</span>`);
    }
    if (state.totalLines > 0) badges.push(`<span class="zl-cv-badge">${h(state.totalLines.toLocaleString())} lines</span>`);
    if (state.encoding) {
      const encLabel = /cp037|cp500|ebcdic/i.test(state.encoding) ? `EBCDIC · ${state.encoding}` : state.encoding;
      badges.push(`<span class="zl-cv-badge">${h(encLabel)}</span>`);
    }
    const ann = buildLineAnnotations(p);
    if (ann.ruleCount > 0) {
      badges.push(`<button type="button" class="zl-cv-badge is-pill is-rule" data-act="cycle-rule" title="Jump through ${ann.ruleCount} business rule${ann.ruleCount === 1 ? '' : 's'}">${ann.ruleCount} ${ann.ruleCount === 1 ? 'rule' : 'rules'}</button>`);
    }
    if (ann.issueCount > 0) {
      badges.push(`<button type="button" class="zl-cv-badge is-pill is-issue is-sev-${hk(ann.topSev)}" data-act="cycle-issue" title="Jump through ${ann.issueCount} health finding${ann.issueCount === 1 ? '' : 's'}">${ann.issueCount} ${ann.issueCount === 1 ? 'issue' : 'issues'}</button>`);
    }
    if (ann.dynCount > 0) {
      badges.push(`<button type="button" class="zl-cv-badge is-pill is-dyn" data-act="next-dyn" title="Jump through ${ann.dynCount} dynamic / runtime-only ${ann.dynCount === 1 ? 'boundary' : 'boundaries'}">⚡ ${ann.dynCount} dynamic</button>`);
    }
    const gd = state.gitDiff;
    if (gd && gd.status !== 'clean' && (gd.hunks.length > 0 || gd.addedCount > 0 || gd.modifiedCount > 0 || gd.deletedCount > 0)) {
      const dParts = [];
      if (gd.addedCount) dParts.push(`+${gd.addedCount}`);
      if (gd.modifiedCount) dParts.push(`~${gd.modifiedCount}`);
      if (gd.deletedCount) dParts.push(`-${gd.deletedCount}`);
      const dLabel = dParts.length ? `Diff ${dParts.join(' ')}` : 'Diff';
      badges.push(`<button type="button" class="zl-cv-badge is-pill is-git-diff${state.gitDiffOpen ? ' is-active' : ''}" data-act="toggle-diff" aria-pressed="${state.gitDiffOpen ? 'true' : 'false'}" title="Toggle inline git diff vs ${hk(gd.base || 'HEAD')}">${h(dLabel)}</button>`);
    }
    elBadges.innerHTML = badges.join('');

    const mockBtn = $a('mock-prog');
    if (mockBtn) mockBtn.hidden = !isCobolProgram() || !state.path;
    const hasCobolIntel = Boolean(window.ZL_COBOL_INTEL && state.lang === 'COBOL' && state.path);
    const paraTreeBtn = $a('para-tree');
    if (paraTreeBtn) paraTreeBtn.hidden = !hasCobolIntel;
    const dataFlowBtn = $a('data-flow');
    if (dataFlowBtn) dataFlowBtn.hidden = !hasCobolIntel;
    const seqBtn = $a('sequence');
    if (seqBtn) seqBtn.hidden = typeof window.ZL_OPEN_SEQUENCE !== 'function' || !state.path;
    const egoBtn = $a('neighborhood');
    if (egoBtn) egoBtn.setAttribute('aria-pressed', isEgoVisible() ? 'true' : 'false');
    const reloadBtn = $a('reload');
    if (reloadBtn) reloadBtn.hidden = !isLiveSource();
    const hideDl = !isLiveSource() || !state.path;
    const dlBtns = drawer.querySelectorAll('[data-act="download"]');
    if (dlBtns && dlBtns.length) dlBtns.forEach((b) => { b.hidden = hideDl; });
    else {
      const dlBtn = $a('download');
      if (dlBtn) dlBtn.hidden = hideDl;
    }

    syncColGuidesBtn();
    syncWrapBtn();
    applyFontSize();
    renderFooter();
  }

  function renderFooter() {
    const parts = [];
    if (state.lines.length) {
      if (state.startLine > 1 || state.hasMore) {
        parts.push(`Showing L${state.startLine}–L${state.endLine} of ${state.totalLines}`);
      } else {
        parts.push(`L1–L${state.endLine}`);
      }
    }
    if (state.selStart > 0) {
      const a = Math.min(state.selStart, state.selEnd || state.selStart);
      const b = Math.max(state.selStart, state.selEnd || state.selStart);
      const label = a === b ? `Selected L${a}` : `Selected L${a}–L${b} (${b - a + 1} lines)`;
      parts.push(label);
      elCopyCodeLbl.textContent = a === b ? `Copy L${a}` : `Copy L${a}–L${b}`;
      if (elCopyPathLbl) elCopyPathLbl.textContent = a === b ? `Copy ref L${a}` : `Copy ref L${a}–L${b}`;
      if (elAskLbl) elAskLbl.textContent = a === b ? `Ask L${a}` : `Ask L${a}–L${b}`;
    } else {
      elCopyCodeLbl.textContent = state.truncated && isLiveSource() ? 'Copy loaded' : 'Copy';
      if (elCopyPathLbl) {
        elCopyPathLbl.textContent = state.hlStart > 0 ? `Copy ref L${state.hlStart}` : 'Copy path';
      }
      if (elAskLbl) elAskLbl.textContent = 'Ask';
    }
    elFtrInfo.textContent = parts.join(' · ');

    const activeLine = state.selStart || state.hlStart || 1;
    const ideUrl = state.path && SC.editorUrl ? SC.editorUrl(state.path, activeLine) : null;
    for (const linkEl of [elIdeLink, elIdeLinkMore]) {
      if (!linkEl) continue;
      if (ideUrl) {
        linkEl.hidden = false;
        linkEl.href = ideUrl;
        linkEl.title = `Open ${state.path}:${activeLine} in IDE`;
      } else {
        linkEl.hidden = true;
        linkEl.removeAttribute('href');
      }
    }
  }

  function renderBanners() {
    const hasOcc = state.occLines.length > 1;
    if (state.context || hasOcc) {
      elCtxBanner.hidden = false;
      elCtxText.textContent = state.context || `Matched ${state.occLines.length} lines`;
      if (hasOcc) {
        elOccCtrls.hidden = false;
        elOccCount.textContent = `${state.occIdx + 1} / ${state.occLines.length} (L${state.occLines[state.occIdx]})`;
      } else {
        elOccCtrls.hidden = true;
      }
    } else {
      elCtxBanner.hidden = true;
      elOccCtrls.hidden = true;
    }

    if (state.offlineExcerpt) {
      elOfflineBanner.hidden = false;
      elOfflineText.textContent = `${state.offlineExcerpt.sourceLabel} from static export — run \`lu floorplan serve\` for full source`;
    } else {
      elOfflineBanner.hidden = true;
    }
  }

  function renderOutline() {
    const list = state.outline || [];
    const rels = buildFileRelations(state.path);
    const btn = $a('outline');
    if (btn) {
      btn.setAttribute('aria-pressed', state.outlineOpen ? 'true' : 'false');
      btn.title = `Toggle outline (${list.length}) & relations (${rels.total})`;
    }
    if (elOutlineCnt) elOutlineCnt.textContent = list.length ? `(${list.length})` : '';
    if (elRelationsCnt) elRelationsCnt.textContent = rels.total ? `(${rels.total})` : '';
    drawer.querySelectorAll('[data-side-tab]').forEach((tabBtn) => {
      const isAct = tabBtn.dataset.sideTab === state.sideTab;
      tabBtn.classList.toggle('is-active', isAct);
      tabBtn.setAttribute('aria-selected', isAct ? 'true' : 'false');
    });
    elOutlinePane.hidden = !state.outlineOpen;
    if (!state.outlineOpen) return;

    const q = (elOutlineFilter.value || '').trim().toLowerCase();
    if (state.sideTab === 'relations') {
      elOutlineFilter.placeholder = 'Filter relations…';
      const chunks = [];
      for (const sec of rels.sections) {
        const items = q
          ? sec.items.filter((it) => it.name.toLowerCase().includes(q) || (it.meta || '').toLowerCase().includes(q) || (it.path || '').toLowerCase().includes(q))
          : sec.items;
        if (!items.length) continue;
        chunks.push(`<li class="zl-cv-rel-sec">${h(sec.title)} (${items.length})</li>`);
        for (const it of items) {
          const nameHtml = it.path
            ? `<button type="button" class="zl-cv-rel-link" data-xref-path="${hk(it.path)}"${it.targetLine ? ` data-xref-line="${Number(it.targetLine)}"` : ''} title="Open ${hk(it.path)}">${h(it.name)}</button>`
            : `<span class="zl-cv-rel-static" title="${hk(it.name)}">${h(it.name)}</span>`;
          const splitBtnHtml = it.path
            ? `<button type="button" class="zl-cv-rel-split" data-split-path="${hk(it.path)}" title="Open ${hk(it.name)} in split pane" aria-label="Open ${hk(it.name)} in split pane">${ICO.split}</button>`
            : '';
          const chipsHtml = (it.lines && it.lines.length)
            ? `<div class="zl-cv-rel-chips">${it.lines.slice(0, 6).map((ln) => `<button type="button" class="zl-cv-rel-chip" data-jump-line="${ln}" title="Jump to line ${ln}">L${ln}</button>`).join('')}${it.lines.length > 6 ? `<span class="zl-cv-outline-meta">+${it.lines.length - 6}</span>` : ''}</div>`
            : '';
          chunks.push(
            `<li class="zl-cv-rel-row"><div class="zl-cv-rel-top">${nameHtml}`
            + `<span style="display:inline-flex;align-items:center;gap:4px;flex:none;">`
            + (it.meta ? `<span class="zl-cv-outline-meta">${h(it.meta)}</span>` : '')
            + `${splitBtnHtml}</span>`
            + `</div>${chipsHtml}</li>`
          );
        }
      }
      if (!chunks.length) {
        elOutlineList.innerHTML = `<li style="padding:10px 8px;color:var(--zl-cv-muted);font-size:12px;">${rels.total ? 'No matching relations.' : 'No relations indexed for this file.'}</li>`;
      } else {
        elOutlineList.innerHTML = chunks.join('');
      }
      return;
    }

    elOutlineFilter.placeholder = 'Filter symbols…';
    const filtered = q ? list.filter((s) => String(s.name || '').toLowerCase().includes(q) || String(s.kind || '').toLowerCase().includes(q)) : list;
    if (!filtered.length) {
      elOutlineList.innerHTML = `<li style="padding:10px 8px;color:var(--zl-cv-muted);font-size:12px;">${list.length ? 'No matching symbols.' : 'No outline symbols for this file.'}</li>`;
      return;
    }
    elOutlineList.innerHTML = filtered.map((s) => (
      `<li><button type="button" class="zl-cv-outline-item" data-jump-line="${Number(s.line) || 1}" title="${hk(s.name)} (${hk(s.kind || '')}) · L${Number(s.line) || 1}">`
      + `<span class="zl-cv-outline-name">${h(s.name)}</span>`
      + `<span class="zl-cv-outline-meta">${h(s.kind || '')} L${Number(s.line) || 1}</span>`
      + `</button></li>`
    )).join('');
  }

  // ---------- Fast Chunked Code Rendering (<16ms initial jump) ----------
  let lastRenderCtx = null;

  function buildRenderContext() {
    return {
      paraMap: buildParagraphLensMap(),
      jclMap: buildJclDdBindingMap(),
      cblMap: buildCobolAssignBindingMap(),
      cobolProg: isCobolProgram(),
      syncSet: state.diagramSync && state.diagramSync.active
        ? findSyncMatchedLines(state.path, state.lines, state.startLine, state.lang, state.isFixedCobol, state.diagramSync)
        : null,
    };
  }

  function buildRowInlineChipsHtml(lineIdx, ctx) {
    const lineNo = state.startLine + lineIdx;
    const text = state.lines[lineIdx] ?? '';
    const chips = [];

    // 1. Paragraph callers & complexity lens
    const para = ctx && ctx.paraMap ? ctx.paraMap.get(lineNo) : null;
    if (para) {
      const cnt = Array.isArray(para.performedBy) ? para.performedBy.length : 0;
      const callerTxt = `${cnt} ${cnt === 1 ? 'caller' : 'callers'}`;
      const cxTxt = para.complexity > 0 ? ` · cx ${para.complexity}` : '';
      chips.push(
        `<button type="button" class="zl-cv-chip is-lens${cnt === 0 ? ' is-zero' : ''}" data-para-lens="${lineNo}" title="${hk(`${para.name}: ${callerTxt}${cxTxt}`)}">${h(callerTxt + cxTxt)}</button>`
      );
    }

    // 2. Inline COPY / INCLUDE Peek toggle
    const inc = detectIncludeOnLine(text, state.lang, state.path, state.isFixedCobol);
    if (inc) {
      if (!inc.hasReplacing && state.lang === 'COBOL' && !text.trimEnd().endsWith('.') && lineIdx + 1 < state.lines.length) {
        const nextCode = extractCobolCodeArea(state.lines[lineIdx + 1], state.isFixedCobol);
        const nextRep = nextCode.match(/\bREPLACING\b(.*)$/i);
        if (nextRep) {
          inc.hasReplacing = true;
          inc.replacingText = String(nextRep[1] || '').trim().slice(0, 80);
        }
      }
      const expanded = state.peeks.has(lineNo);
      chips.push(
        `<button type="button" class="zl-cv-chip is-peek${expanded ? ' is-active' : ''}" data-peek-line="${lineNo}" data-peek-member="${hk(inc.member)}" data-peek-path="${hk(inc.path)}"${inc.hasReplacing ? ` data-peek-rep="${hk(inc.replacingText || '1')}"` : ''} aria-expanded="${expanded ? 'true' : 'false'}" title="Peek ${hk(inc.member)} inline">Peek</button>`
      );
    }

    // 3. JCL DD -> COBOL ASSIGN TO binding chip
    const jclBind = ctx && ctx.jclMap ? ctx.jclMap.get(lineNo) : null;
    if (jclBind) {
      const lbl = `→ ${jclBind.targetName} · ASSIGN TO ${jclBind.dd}`;
      const bindCtx = `ASSIGN TO ${jclBind.dd} (from ${state.label}${jclBind.step ? '.' + jclBind.step : ''})`;
      chips.push(
        `<button type="button" class="zl-cv-chip is-bind" data-bind-target="${hk(jclBind.targetPath)}" data-bind-dd="${hk(jclBind.dd)}" data-bind-ctx="${hk(bindCtx)}" title="Jump to ${hk(jclBind.targetPath)} ASSIGN TO ${hk(jclBind.dd)}">${h(lbl)}</button>`
      );
    }

    // 4. COBOL ASSIGN TO -> JCL DD binding chip
    const cblBind = ctx && ctx.cblMap ? ctx.cblMap.get(lineNo) : null;
    if (cblBind && cblBind.bindings.length) {
      const first = cblBind.bindings[0];
      const baseLbl = `← ${first.job}${first.step ? '.' + first.step : ''}`;
      const lbl = cblBind.bindings.length > 1 ? `${baseLbl} +${cblBind.bindings.length - 1}` : baseLbl;
      chips.push(
        `<button type="button" class="zl-cv-chip is-bind" data-cobol-bind-line="${lineNo}" title="Jump to JCL DD ${hk(cblBind.dd)}">${h(lbl)}</button>`
      );
    }

    // 5. COBOL CALL / EXEC CICS / EXEC SQL boundary Mock pill
    if (ctx && ctx.cobolProg) {
      const bnd = detectCobolBoundary(text, state.isFixedCobol);
      if (bnd) {
        chips.push(
          `<button type="button" class="zl-cv-chip is-mock" data-mock-line="${lineNo}" data-mock-boundary="${hk(bnd.boundary)}" data-mock-target="${hk(bnd.target)}" title="Mock ${hk(bnd.boundary)} ${hk(bnd.target)} at L${lineNo}">Mock</button>`
        );
      }
    }

    return chips.length ? `<span class="zl-cv-inline-chips">${chips.join('')}</span>` : '';
  }

  function buildRowCodeHtml(lineIdx, ctx) {
    const lineNo = state.startLine + lineIdx;
    const text = state.lines[lineIdx] ?? '';
    let codeHtml = highlightLine(
      text,
      state.lang,
      state.path,
      state.lang === 'COBOL' ? state.isFixedCobol : undefined
    );
    if (state.findOpen && state.findQuery && !state.findError) {
      const curMatch = state.findMatches[state.findIdx];
      const activeOffset = (curMatch && curMatch.lineNo === lineNo) ? curMatch.start : -1;
      codeHtml = applyFindMarks(codeHtml, text, state.findQuery, state.findCase, activeOffset, state.findRegex);
    }
    const chipsHtml = buildRowInlineChipsHtml(lineIdx, ctx || lastRenderCtx);
    return codeHtml + chipsHtml;
  }

  function buildAnnGutterHtml(lineNo, ann) {
    if (!ann || (!ann.ruleCount && !ann.issueCount && !ann.dynCount)) return '';
    const entry = ann.byLine.get(lineNo);
    const dynList = entry && Array.isArray(entry.dynamics) ? entry.dynamics : [];
    if (!entry || (!entry.rules.length && !entry.issues.length && !dynList.length)) {
      return '<span class="zl-cv-ann-slot" aria-hidden="true"></span>';
    }
    let cls = 'is-rule-check';
    let glyph = 'R';
    if (entry.issues.length) {
      let top = 'low';
      for (const iss of entry.issues) {
        if ((SEV_RANK[iss.severity] || 0) > (SEV_RANK[top] || 0)) top = iss.severity;
      }
      cls = `is-sev-${top}`;
      glyph = '!';
      if (dynList.length) cls += ' zl-cv-ann-dyn';
    } else if (dynList.length) {
      cls = 'zl-cv-ann-dyn is-dyn';
      glyph = '⚡';
    } else if (entry.rules.some((r) => r.kind === 'calculation')) {
      cls = 'is-rule-calc';
    }
    const parts = [];
    if (entry.issues.length) parts.push(`${entry.issues.length} health finding${entry.issues.length === 1 ? '' : 's'}`);
    if (dynList.length) parts.push(`${dynList.length} dynamic runtime ${dynList.length === 1 ? 'boundary' : 'boundaries'}`);
    if (entry.rules.length) parts.push(`${entry.rules.length} business rule${entry.rules.length === 1 ? '' : 's'}`);
    const label = `Line ${lineNo}: ${parts.join(', ')}`;
    return `<span class="zl-cv-ann-slot"><button type="button" class="zl-cv-ann-btn ${cls}" data-ann-line="${lineNo}" title="${hk(label)}" aria-label="${hk(label)}">${glyph}</button></span>`;
  }

  function buildRowHtml(lineIdx, ann, ctx) {
    const lineNo = state.startLine + lineIdx;
    const isHl = state.hlStart > 0 && lineNo >= state.hlStart && lineNo <= (state.hlEnd || state.hlStart);
    const isOcc = state.occLines.length > 1 && state.occLines.includes(lineNo);
    const selA = Math.min(state.selStart, state.selEnd || state.selStart);
    const selB = Math.max(state.selStart, state.selEnd || state.selStart);
    const isSel = state.selStart > 0 && lineNo >= selA && lineNo <= selB;
    const flowRole = state.flowHighlights.get(lineNo) || '';
    const flowCls = flowRole ? ` is-flow-${flowRole}` : '';
    const gd = state.gitDiff;
    const isGitAdd = Boolean(gd && gd.addedSet.has(lineNo));
    const isGitMod = Boolean(gd && !isGitAdd && gd.modifiedSet.has(lineNo));
    const isGitDelBefore = Boolean(gd && lineNo === 1 && gd.deletedAfterSet.has(0));
    const isGitDelAfter = Boolean(gd && gd.deletedAfterSet.has(lineNo));
    const isSync = Boolean(ctx && ctx.syncSet && ctx.syncSet.has(lineNo));
    const codeHtml = buildRowCodeHtml(lineIdx, ctx);
    const annHtml = buildAnnGutterHtml(lineNo, ann);
    const gitBarHtml = gd ? '<span class="zl-cv-git-bar" aria-hidden="true"></span>' : '';
    const cls = `zl-cv-row${isOcc ? ' is-occ' : ''}${flowCls}${isHl ? ' is-hl' : ''}${isSel ? ' is-selected' : ''}${isSync ? ' is-sync-match' : ''}${isGitAdd ? ' is-git-added' : ''}${isGitMod ? ' is-git-modified' : ''}${isGitDelBefore ? ' is-git-deleted-before' : ''}${isGitDelAfter ? ' is-git-deleted-after' : ''}`;
    let out = '';
    if (state.gitDiffOpen && gd && gd.removedBefore.has(lineNo)) {
      out += buildRemovedLinesHtml(gd.removedBefore.get(lineNo));
    }
    out += `<div class="${cls}" data-line="${lineNo}">${gitBarHtml}<button type="button" class="zl-cv-ln" data-ln="${lineNo}" aria-label="Line ${lineNo}">${lineNo}</button>${annHtml}<span class="zl-cv-code">${codeHtml}</span></div>`;
    if (state.gitDiffOpen && gd && gd.removedAfter.has(lineNo)) {
      out += buildRemovedLinesHtml(gd.removedAfter.get(lineNo));
    }
    if (state.peeks.has(lineNo)) {
      out += buildPeekCardHtml(lineNo, state.peeks.get(lineNo));
    }
    return out;
  }

  function cancelPendingChunks() {
    if (state.chunkRaf) {
      cancelAnimationFrame(state.chunkRaf);
      state.chunkRaf = 0;
    }
    state.renderGen += 1;
  }

  function getVisibleLine() {
    if (!state.lines.length) return state.startLine || 1;
    const scrollTop = Number(elViewport.scrollTop) || 0;
    const rows = elViewport.querySelectorAll ? elViewport.querySelectorAll('.zl-cv-row[data-line]') : [];
    if (rows && rows.length) {
      let bestLine = 0;
      for (const row of rows) {
        const ln = Number(row.dataset && row.dataset.line) || 0;
        if (!ln) continue;
        const top = typeof row.offsetTop === 'number' ? row.offsetTop : NaN;
        if (Number.isFinite(top)) {
          if (top >= scrollTop) return ln;
          bestLine = ln;
        }
      }
      if (bestLine > 0) return bestLine;
    }
    const lh = getLineHeightPx();
    const topBar = elViewport.querySelector ? elViewport.querySelector('.zl-cv-load-bar:not(.is-bottom)') : null;
    const topBarH = topBar && typeof topBar.offsetHeight === 'number' ? topBar.offsetHeight : 0;
    const estIdx = lh > 0 ? Math.max(0, Math.floor(Math.max(0, scrollTop - topBarH - 6) / lh)) : 0;
    const clampedIdx = Math.min(state.lines.length - 1, estIdx);
    return state.startLine + clampedIdx;
  }

  function scrollToLine(lineNo, behavior) {
    if (!lineNo || lineNo < state.startLine || lineNo > state.endLine) return;
    const row = elViewport.querySelector(`.zl-cv-row[data-line="${lineNo}"]`);
    const topBar = elViewport.querySelector('.zl-cv-load-bar:not(.is-bottom)');
    const topBarH = topBar ? topBar.offsetHeight : 0;
    if (row) {
      const targetTop = Math.max(0, row.offsetTop - Math.floor(elViewport.clientHeight * 0.30));
      elViewport.scrollTo({ top: targetTop, behavior: behavior || 'auto' });
    } else {
      const idx = lineNo - state.startLine;
      const estTop = Math.max(0, topBarH + 6 + idx * getLineHeightPx() - Math.floor(elViewport.clientHeight * 0.30));
      elViewport.scrollTo({ top: estTop, behavior: behavior || 'auto' });
    }
  }

  function renderCodeViewport(targetLine) {
    cancelPendingChunks();
    const gen = state.renderGen;
    const total = state.lines.length;
    const colCls = colGuidesActive() ? ' has-col-guides' : '';
    const wrapCls = state.wrap ? ' is-wrap' : '';
    const diffCls = state.gitDiffOpen ? ' is-diff-open' : '';
    const ann = buildLineAnnotations(state.path);
    const ctx = buildRenderContext();
    lastRenderCtx = ctx;
    const lh = getLineHeightPx();

    let topBar = '';
    if (state.startLine > 1 && isLiveSource()) {
      const prevStart = Math.max(1, state.startLine - 2000);
      topBar = `<div class="zl-cv-load-bar"><span>Lines 1–${state.startLine - 1} not loaded</span>`
        + `<button type="button" class="zl-cv-load-btn" data-act="load-earlier">Load earlier lines (${prevStart}–${state.startLine - 1})</button></div>`;
    }
    let botBar = '';
    if (state.hasMore && isLiveSource()) {
      const nextEnd = Math.min(state.totalLines || (state.endLine + 2000), state.endLine + 2000);
      botBar = `<div class="zl-cv-load-bar is-bottom"><span>Showing through line ${state.endLine} of ${state.totalLines}</span>`
        + `<button type="button" class="zl-cv-load-btn" data-act="load-more">Load more lines (${state.endLine + 1}–${nextEnd})</button></div>`;
    }

    if (!total) {
      elViewport.innerHTML = `${topBar}<div class="zl-cv-state"><div class="zl-cv-card"><p>Empty file (0 lines).</p></div></div>${botBar}`;
      return;
    }

    const focusLine = targetLine && targetLine >= state.startLine && targetLine <= state.endLine
      ? targetLine
      : (state.hlStart >= state.startLine && state.hlStart <= state.endLine ? state.hlStart : state.startLine);
    const focusIdx = Math.max(0, Math.min(total - 1, focusLine - state.startLine));

    // Fast path for <= 600 lines: render synchronously in one pass
    if (total <= 600) {
      const parts = new Array(total);
      for (let i = 0; i < total; i++) parts[i] = buildRowHtml(i, ann, ctx);
      elViewport.innerHTML = `${topBar}<div class="zl-cv-lines${colCls}${wrapCls}${diffCls}">${parts.join('')}</div>${botBar}`;
      if (targetLine) scrollToLine(targetLine);
      return;
    }

    // Large file path: render viewport window immediately (<16ms), then hydrate outward per rAF
    const winStart = Math.max(0, focusIdx - 150);
    const winEnd = Math.min(total, focusIdx + 250);
    const winRows = [];
    for (let i = winStart; i < winEnd; i++) winRows.push(buildRowHtml(i, ann, ctx));

    const aboveH = winStart * lh;
    const belowH = (total - winEnd) * lh;

    elViewport.innerHTML = `${topBar}<div class="zl-cv-lines${colCls}${wrapCls}${diffCls}">`
      + `<div data-slot="above" style="height:${aboveH}px"></div>`
      + `<div data-slot="body">${winRows.join('')}</div>`
      + `<div data-slot="below" style="height:${belowH}px"></div>`
      + `</div>${botBar}`;

    if (targetLine) scrollToLine(targetLine);

    let lo = winStart;
    let hi = winEnd;
    const CHUNK = 350;

    const step = () => {
      if (gen !== state.renderGen) return;
      const aboveSlot = elViewport.querySelector('[data-slot="above"]');
      const bodySlot = elViewport.querySelector('[data-slot="body"]');
      const belowSlot = elViewport.querySelector('[data-slot="below"]');
      if (!aboveSlot || !bodySlot || !belowSlot) return;
      const curLh = getLineHeightPx();

      if (hi < total) {
        const nextHi = Math.min(total, hi + CHUNK);
        const buf = [];
        for (let i = hi; i < nextHi; i++) buf.push(buildRowHtml(i, ann, ctx));
        bodySlot.insertAdjacentHTML('beforeend', buf.join(''));
        hi = nextHi;
        belowSlot.style.height = `${(total - hi) * curLh}px`;
      } else if (lo > 0) {
        const nextLo = Math.max(0, lo - CHUNK);
        const buf = [];
        for (let i = nextLo; i < lo; i++) buf.push(buildRowHtml(i, ann, ctx));
        const prevScroll = elViewport.scrollTop;
        const prevH = elViewport.scrollHeight;
        bodySlot.insertAdjacentHTML('afterbegin', buf.join(''));
        lo = nextLo;
        aboveSlot.style.height = `${lo * curLh}px`;
        const nextH = elViewport.scrollHeight;
        if (typeof prevH === 'number' && typeof nextH === 'number' && Number.isFinite(nextH - prevH)) {
          elViewport.scrollTop = Math.max(0, prevScroll + (nextH - prevH));
        } else {
          elViewport.scrollTop = prevScroll;
        }
      }

      if (lo > 0 || hi < total) {
        state.chunkRaf = requestAnimationFrame(step);
      } else {
        state.chunkRaf = 0;
      }
    };
    state.chunkRaf = requestAnimationFrame(step);
  }

  function updateRowHighlightClasses() {
    const selA = Math.min(state.selStart, state.selEnd || state.selStart);
    const selB = Math.max(state.selStart, state.selEnd || state.selStart);
    elViewport.querySelectorAll('.zl-cv-row').forEach((row) => {
      const ln = Number(row.dataset.line);
      const isHl = state.hlStart > 0 && ln >= state.hlStart && ln <= (state.hlEnd || state.hlStart);
      const isSel = state.selStart > 0 && ln >= selA && ln <= selB;
      row.classList.toggle('is-hl', isHl);
      row.classList.toggle('is-selected', isSel);
    });
    renderFooter();
    syncUrlHash();
  }

  const FLOW_ROLE_RANK = { write: 4, pass: 3, cond: 2, read: 1 };

  function applyFlowHighlightClasses() {
    const rows = elViewport.querySelectorAll ? elViewport.querySelectorAll('.zl-cv-row[data-line]') : [];
    rows.forEach((row) => {
      const ln = Number(row.dataset?.line || (row.getAttribute && row.getAttribute('data-line'))) || 0;
      const role = ln ? (state.flowHighlights.get(ln) || '') : '';
      row.classList.toggle('is-flow-write', role === 'write');
      row.classList.toggle('is-flow-read', role === 'read');
      row.classList.toggle('is-flow-cond', role === 'cond');
      row.classList.toggle('is-flow-pass', role === 'pass');
    });
  }

  function setFlowHighlights(events) {
    state.flowHighlights.clear();
    if (Array.isArray(events)) {
      for (const ev of events) {
        if (!ev || typeof ev !== 'object') continue;
        const ln = Math.floor(Number(ev.line) || 0);
        const role = String(ev.role || '').trim().toLowerCase();
        if (ln < 1 || !FLOW_ROLE_RANK[role]) continue;
        const prev = state.flowHighlights.get(ln);
        if (!prev || FLOW_ROLE_RANK[role] >= FLOW_ROLE_RANK[prev]) {
          state.flowHighlights.set(ln, role);
        }
      }
    }
    applyFlowHighlightClasses();
  }

  function emitCodeLoaded() {
    if (typeof window.dispatchEvent !== 'function') return;
    const detail = { path: state.path, language: state.lang };
    try {
      if (typeof CustomEvent === 'function') {
        window.dispatchEvent(new CustomEvent('zl-code-loaded', { detail }));
      } else {
        window.dispatchEvent({ type: 'zl-code-loaded', detail });
      }
    } catch { /* ignore */ }
  }

  function getPublicState() {
    return {
      open: Boolean(state.open),
      path: state.path,
      name: state.label,
      language: state.lang,
      kind: state.kind,
      lines: Array.isArray(state.lines) ? state.lines.slice() : [],
      startLine: state.startLine,
      endLine: state.endLine,
      analysis: state.analysis,
      splitOpen: Boolean(state.split.open),
      splitPath: state.split.path,
      splitLanguage: state.split.lang,
      splitLines: Array.isArray(state.split.lines) ? state.split.lines.slice() : [],
      splitStartLine: state.split.startLine,
    };
  }

  function getPublicMeta() {
    return {
      open: Boolean(state.open),
      path: state.path,
      name: state.label,
      language: state.lang,
      kind: state.kind,
      startLine: state.startLine,
      endLine: state.endLine,
      splitOpen: Boolean(state.split.open),
      splitPath: state.split.path,
      splitLanguage: state.split.lang,
      splitStartLine: state.split.startLine,
    };
  }

  // ---------- Offline Metadata Summary & Error Views ----------
  function renderOfflineSummary(path) {
    cancelPendingChunks();
    ensureFileIndex();
    const G = getGraph();
    const f = filesByPath.get(path);
    const code = (G.code && G.code[path]) || {};
    const rulesObj = (G.rules && G.rules[path]) || {};
    const rules = Array.isArray(rulesObj.rules) ? rulesObj.rules : [];
    const ideUrl = SC.editorUrl ? SC.editorUrl(path, state.hlStart || 1) : null;

    const calls = Array.isArray(code.calls) ? code.calls : [];
    const copies = Array.isArray(code.copies) ? code.copies : [];
    const data = Array.isArray(code.data) ? code.data : [];
    const syms = f && Array.isArray(f.s) ? f.s : [];

    const statsHtml = `<div class="zl-cv-meta-grid">`
      + `<div class="zl-cv-stat"><b>${h(state.lang || 'Unknown')}</b><span>Language</span></div>`
      + `<div class="zl-cv-stat"><b>${h((f && f.kind) || state.kind || 'file')}</b><span>Kind</span></div>`
      + `<div class="zl-cv-stat"><b>${h(f && f.loc ? f.loc.toLocaleString() : '—')}</b><span>Lines of code</span></div>`
      + (code.complexity && code.complexity.max ? `<div class="zl-cv-stat"><b>${h(code.complexity.max)}</b><span>Max complexity</span></div>` : '')
      + `</div>`;

    const mkList = (title, items) => items.length
      ? `<div class="zl-cv-card"><h3>${h(title)} (${items.length})</h3><ul class="zl-cv-meta-list">${items.join('')}</ul></div>`
      : '';

    const callItems = calls.slice(0, 30).map((c) => {
      const targetPath = c[2] || '';
      const linesTxt = Array.isArray(c[1]) && c[1].length ? `L${c[1].slice(0, 4).join(', L')}` : '';
      const left = targetPath
        ? `<button type="button" class="zl-cv-meta-link" data-xref-path="${hk(targetPath)}">${h(c[0])}</button>`
        : `<span>${h(c[0])}</span>`;
      return `<li class="zl-cv-meta-row">${left}<span style="color:var(--zl-cv-muted)">${h(linesTxt)}</span></li>`;
    });

    const copyItems = copies.slice(0, 30).map((c) => {
      const targetPath = c[2] || '';
      const linesTxt = Array.isArray(c[1]) && c[1].length ? `L${c[1].slice(0, 4).join(', L')}` : '';
      const left = targetPath
        ? `<button type="button" class="zl-cv-meta-link" data-xref-path="${hk(targetPath)}">${h(c[0])}</button>`
        : `<span>${h(c[0])}</span>`;
      return `<li class="zl-cv-meta-row">${left}<span style="color:var(--zl-cv-muted)">${h(linesTxt)}</span></li>`;
    });

    const symItems = syms.slice(0, 30).map((s) => (
      `<li class="zl-cv-meta-row"><span style="font-family:var(--mono)">${h(s[0])}</span>`
      + `<span style="color:var(--zl-cv-muted)">${h(s[1] || 'symbol')} · L${Number(s[2]) || 1}</span></li>`
    ));

    const dataItems = data.slice(0, 30).map((d) => (
      `<li class="zl-cv-meta-row"><span style="font-family:var(--mono)">${h(d[0])}</span>`
      + `<span style="color:var(--zl-cv-muted)">${h(d[2] || d[1] || '')}${Array.isArray(d[3]) && d[3].length ? ' · L' + (Number(d[3][0]) || 1) : ''}</span></li>`
    ));

    const ruleItems = rules.slice(0, 20).map((r) => (
      `<li class="zl-cv-meta-row"><span>${h(r[0])}</span>`
      + `<span style="color:var(--zl-cv-muted);white-space:nowrap">${h(r[4] ? r[4] + ' · ' : '')}L${Number(r[2]) || 1}</span></li>`
    ));

    elViewport.innerHTML = `<div class="zl-cv-state">`
      + `<div class="zl-cv-card">`
      + `<h3>Static export — live source server not running</h3>`
      + `<p>Static HTML exports do not bundle full source text. Start the local Floorplan server with the code viewer enabled to browse, search, and jump through source files in the browser:</p>`
      + `<div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px;">`
      + `<span class="zl-cv-cmd"><code>lu floorplan serve --code-viewer</code>`
      + `<button type="button" class="zl-cv-btn" data-act="copy-serve" data-cmd="lu floorplan serve --code-viewer" title="Copy command">${ICO.copy}<span>Copy</span></button></span>`
      + (ideUrl ? `<a class="zl-cv-load-btn" href="${hk(ideUrl)}" style="text-decoration:none;display:inline-flex;align-items:center;gap:5px;">Open in IDE</a>` : '')
      + `</div></div>`
      + (f && f.d ? `<div class="zl-cv-card"><h3>Summary</h3><p>${h(f.d)}</p>${statsHtml}</div>` : `<div class="zl-cv-card">${statsHtml}</div>`)
      + mkList('Symbols & Steps', symItems)
      + mkList('Calls', callItems)
      + mkList('Copybooks & Includes', copyItems)
      + mkList('Data Accessed', dataItems)
      + mkList('Extracted Business Rules', ruleItems)
      + `</div>`;
  }

  const CODE_SKELETON_WIDTHS = ['38%', '72%', '56%', '84%', '46%', '68%', '78%', '32%', '64%', '88%', '52%', '74%', '42%', '60%'];
  function renderLoadingSkeletonHtml(pathLabel, count = 14) {
    const n = Math.max(4, Math.min(24, Math.floor(Number(count) || 14)));
    const rows = [];
    for (let i = 0; i < n; i++) {
      const w = CODE_SKELETON_WIDTHS[i % CODE_SKELETON_WIDTHS.length];
      rows.push(
        `<div class="zl-code-skeleton-row" aria-hidden="true">`
        + `<span class="zl-code-skeleton-ln"></span>`
        + `<span class="zl-code-skeleton-bar" style="width:${w}"></span>`
        + `</div>`
      );
    }
    return `<div class="zl-code-skeleton" role="status" aria-busy="true">`
      + `<div class="zl-code-skeleton-hdr">Loading ${h(pathLabel || 'source')}…</div>`
      + rows.join('')
      + `</div>`;
  }

  function describeSourceError(err) {
    const code = (err && err.code) || 'error';
    const status = Number(err && err.status) || 0;
    const msg = (err && err.error) || (err && err.message) || 'Could not load source file.';
    const loc = getLocation();
    const isFileProto = Boolean(loc && loc.protocol === 'file:');

    if (code === 'too_large') {
      const sz = err.sizeBytes ? `${(err.sizeBytes / (1024 * 1024)).toFixed(2)} MiB` : '';
      const mx = err.maxBytes ? `${(err.maxBytes / (1024 * 1024)).toFixed(1)} MiB` : '5 MiB';
      return {
        title: 'File exceeds viewer size limit',
        detail: `${sz ? `This file is ${sz} ` : 'This file is too large '}(limit ${mx}). Open it directly in your IDE.`,
        cmd: '',
        canRetry: true,
        canReload: false,
      };
    }
    if (code === 'binary_file') {
      return {
        title: 'Binary file',
        detail: 'This file contains binary data and cannot be rendered as source text.',
        cmd: '',
        canRetry: false,
        canReload: false,
      };
    }
    if (status === 403 || code === 'forbidden' || code === 'unauthorized') {
      const isPolicyForbidden = code === 'forbidden';
      return {
        title: 'Source access blocked (HTTP 403)',
        detail: isPolicyForbidden
          ? 'This file is outside the served repository root, inside the map output directory (--out), or excluded by the source security policy. Serve the repository root directly with the code viewer enabled:'
          : 'The Floorplan server blocked this source request. Common causes: the file is outside the served repo root, the server was started without --code-viewer, the Host/Origin policy rejected the request, or the server restarted with a new session token (reload the page):',
        cmd: 'lu floorplan serve <repo> --code-viewer',
        canRetry: !isPolicyForbidden,
        canReload: !isPolicyForbidden,
      };
    }
    if (code === 'disabled' || isFileProto) {
      return {
        title: isFileProto ? 'Static export — live source unavailable' : 'Live code viewer disabled',
        detail: 'Static HTML exports do not bundle full source text, or the server was started without --code-viewer. Serve the repository live to inspect source files:',
        cmd: 'lu floorplan serve --code-viewer',
        canRetry: !isFileProto,
        canReload: false,
      };
    }
    if (code === 'not_found' || status === 404) {
      return {
        title: 'File not found on disk',
        detail: 'This file could not be loaded — it may have been moved or deleted since the last scan, or you are viewing a static HTML export that does not bundle full source text. Re-scan or serve live:',
        cmd: 'lu floorplan serve --code-viewer',
        canRetry: true,
        canReload: false,
      };
    }
    return {
      title: 'Unable to load source',
      detail: msg,
      cmd: '',
      canRetry: true,
      canReload: false,
    };
  }

  function renderErrorState(err) {
    cancelPendingChunks();
    const info = describeSourceError(err);
    const ideUrl = state.path && SC.editorUrl ? SC.editorUrl(state.path, state.hlStart || 1) : null;
    const cmdHtml = info.cmd
      ? `<div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:10px;">`
        + `<span class="zl-cv-cmd"><code>${h(info.cmd)}</code>`
        + `<button type="button" class="zl-cv-btn" data-act="copy-serve" data-cmd="${hk(info.cmd)}" title="Copy command">${ICO.copy}<span>Copy</span></button></span>`
        + `</div>`
      : '';
    elViewport.innerHTML = `<div class="zl-cv-state"><div class="zl-cv-card">`
      + `<h3>${h(info.title)}</h3>`
      + `<p>${h(info.detail)}</p>`
      + cmdHtml
      + `<div style="display:flex;gap:8px;flex-wrap:wrap;">`
      + (info.canReload ? `<button type="button" class="zl-cv-load-btn" data-act="reload-page">Reload page</button>` : '')
      + (info.canRetry ? `<button type="button" class="zl-cv-load-btn" data-act="retry">Retry</button>` : '')
      + (ideUrl ? `<a class="zl-cv-load-btn" href="${hk(ideUrl)}" style="text-decoration:none;">Open in IDE</a>` : '')
      + `</div></div></div>`;
  }

  // ---------- Find in File (Substring + Regex + Live /api/source/search) ----------
  function syncFindStat() {
    elFindInput.classList.toggle('is-invalid', Boolean(state.findError));
    elFindStat.classList.toggle('is-err', Boolean(state.findError));
    if (state.findError) {
      elFindStat.textContent = state.findError;
      return;
    }
    if (!state.findQuery) {
      elFindStat.textContent = '';
      return;
    }
    if (state.findMatches.length) {
      const plus = state.findRemoteTruncated ? '+' : '';
      elFindStat.textContent = `${state.findIdx + 1} / ${state.findMatches.length}${plus}`;
    } else {
      elFindStat.textContent = '0 / 0';
    }
  }

  function computeLocalFindMatches() {
    const q = state.findQuery;
    state.findMatches = [];
    state.findIdx = -1;
    state.findError = '';
    state.findRemote = false;
    state.findRemoteTruncated = false;
    if (!q || !state.lines.length) {
      syncFindStat();
      return;
    }
    if (state.findRegex) {
      const compiled = compileFindRegex(q, state.findCase, true);
      if (compiled.error || !compiled.re) {
        state.findError = compiled.error || 'Invalid regex';
        syncFindStat();
        return;
      }
      const re = compiled.re;
      for (let i = 0; i < state.lines.length; i++) {
        const text = state.lines[i] || '';
        re.lastIndex = 0;
        let m;
        while ((m = re.exec(text)) !== null) {
          if (!m[0].length) {
            re.lastIndex += 1;
            if (re.lastIndex > text.length) break;
            continue;
          }
          state.findMatches.push({ lineNo: state.startLine + i, start: m.index, end: m.index + m[0].length });
          if (state.findMatches.length >= 2000) break;
        }
        if (state.findMatches.length >= 2000) break;
      }
    } else {
      const needle = state.findCase ? q : q.toLowerCase();
      const nLen = needle.length;
      for (let i = 0; i < state.lines.length; i++) {
        const text = state.lines[i] || '';
        const hay = state.findCase ? text : text.toLowerCase();
        let pos = 0;
        let idx;
        while ((idx = hay.indexOf(needle, pos)) !== -1) {
          state.findMatches.push({ lineNo: state.startLine + i, start: idx, end: idx + nLen });
          pos = idx + nLen;
          if (state.findMatches.length >= 2000) break;
        }
        if (state.findMatches.length >= 2000) break;
      }
    }
    if (state.findMatches.length) state.findIdx = 0;
    syncFindStat();
  }

  async function apiSearchSource(path, query, caseSensitive, regex, signal) {
    const url = '/api/source/search?path=' + encodeURIComponent(path)
      + '&q=' + encodeURIComponent(query)
      + '&case=' + (caseSensitive ? '1' : '0')
      + '&regex=' + (regex ? '1' : '0');
    const resp = await fetch(url, {
      headers: { 'X-Floorplan-Token': String(window.FLOORPLAN_SERVER?.token || '') },
      signal,
    });
    const data = await resp.json().catch(() => ({ error: `HTTP ${resp.status}`, code: 'error' }));
    if (!resp.ok) {
      const err = Object.assign(new Error(data.error || `HTTP ${resp.status}`), data, { status: resp.status });
      throw err;
    }
    return data;
  }

  function computeFindMatches(triggerRender = false) {
    if (state.searchCtrl) {
      try { state.searchCtrl.abort(); } catch {}
      state.searchCtrl = null;
    }
    const q = state.findQuery;
    if (!q) {
      state.findMatches = [];
      state.findIdx = -1;
      state.findError = '';
      state.findRemote = false;
      state.findRemoteTruncated = false;
      syncFindStat();
      if (triggerRender) renderCodeViewport(0);
      return;
    }
    if (state.findRegex) {
      const check = compileFindRegex(q, state.findCase, true);
      if (check.error) {
        state.findMatches = [];
        state.findIdx = -1;
        state.findError = check.error;
        state.findRemote = false;
        state.findRemoteTruncated = false;
        syncFindStat();
        if (triggerRender) renderCodeViewport(0);
        return;
      }
    }
    // Live truncated files use whole-file /api/source/search
    if (isLiveSource() && state.truncated && state.path && typeof fetch === 'function') {
      const ctrl = new AbortController();
      state.searchCtrl = ctrl;
      const reqPath = state.path;
      const reqQ = q;
      const reqCase = state.findCase;
      const reqRegex = state.findRegex;
      elFindStat.textContent = '…';
      apiSearchSource(reqPath, reqQ, reqCase, reqRegex, ctrl.signal).then((data) => {
        if (state.searchCtrl !== ctrl || state.path !== reqPath || state.findQuery !== reqQ || !state.open) return;
        const matches = Array.isArray(data.matches)
          ? data.matches.map((m) => ({ lineNo: Number(m.line) || 1, start: Number(m.start) || 0, end: Number(m.end) || 0 }))
          : [];
        state.findMatches = matches;
        state.findRemote = true;
        state.findRemoteTruncated = Boolean(data.truncated);
        state.findError = '';
        if (matches.length) {
          const inWin = matches.findIndex((m) => m.lineNo >= state.startLine && m.lineNo <= state.endLine);
          state.findIdx = inWin >= 0 ? inWin : 0;
        } else {
          state.findIdx = -1;
        }
        syncFindStat();
        const cur = state.findMatches[state.findIdx];
        if (cur && (cur.lineNo < state.startLine || cur.lineNo > state.endLine)) {
          fetchSourceWindow(state.path, cur.lineNo, cur.lineNo, { preserveFind: true });
        } else {
          renderCodeViewport(cur ? cur.lineNo : 0);
        }
      }).catch((err) => {
        if (state.searchCtrl !== ctrl) return;
        if (err && err.name === 'AbortError') return;
        if (err && err.status === 400) {
          state.findMatches = [];
          state.findIdx = -1;
          state.findError = 'Invalid regex';
          syncFindStat();
          renderCodeViewport(0);
          return;
        }
        // Fallback to local loaded lines if remote search unavailable
        computeLocalFindMatches();
        renderCodeViewport(state.findMatches[state.findIdx]?.lineNo || 0);
      });
      return;
    }

    computeLocalFindMatches();
    if (triggerRender) renderCodeViewport(state.findMatches[state.findIdx]?.lineNo || 0);
  }

  function stepFind(delta) {
    if (!state.findMatches.length) return;
    const prevMatch = state.findMatches[state.findIdx];
    state.findIdx = (state.findIdx + delta + state.findMatches.length) % state.findMatches.length;
    const m = state.findMatches[state.findIdx];
    syncFindStat();

    if (m.lineNo < state.startLine || m.lineNo > state.endLine) {
      if (isLiveSource() && state.path) {
        fetchSourceWindow(state.path, m.lineNo, m.lineNo, { preserveFind: true });
      }
      announce(`Match ${state.findIdx + 1} of ${state.findMatches.length} on line ${m.lineNo}`);
      return;
    }

    // In-place .is-cur update avoids full DOM rebuild & preserves scrollLeft on large files
    const newRow = elViewport.querySelector(`.zl-cv-row[data-line="${m.lineNo}"]`);
    if (newRow) {
      elViewport.querySelectorAll('mark.zl-cv-mark.is-cur').forEach((el) => el.classList.remove('is-cur'));
      if (prevMatch && prevMatch.lineNo !== m.lineNo) {
        const prevRow = elViewport.querySelector(`.zl-cv-row[data-line="${prevMatch.lineNo}"]`);
        if (prevRow) {
          prevRow.querySelectorAll('mark.zl-cv-mark.is-cur').forEach((el) => el.classList.remove('is-cur'));
        }
      }
      const sameLineCount = state.findMatches.filter((x) => x.lineNo === m.lineNo).length;
      if (sameLineCount === 1) {
        newRow.querySelectorAll('mark.zl-cv-mark').forEach((el) => el.classList.add('is-cur'));
      } else {
        const codeEl = newRow.querySelector('.zl-cv-code');
        const idx = m.lineNo - state.startLine;
        if (codeEl && idx >= 0 && idx < state.lines.length) {
          codeEl.innerHTML = buildRowCodeHtml(idx);
        }
      }
      scrollToLine(m.lineNo, 'smooth');
    } else {
      renderCodeViewport(m.lineNo);
    }
    announce(`Match ${state.findIdx + 1} of ${state.findMatches.length} on line ${m.lineNo}`);
  }

  function openFind(initialQuery) {
    if (state.gotoOpen) closeGoto(false);
    closeSwitcher(false);
    state.findOpen = true;
    elFindBar.hidden = false;
    $a('find').setAttribute('aria-pressed', 'true');
    if (typeof initialQuery === 'string') {
      elFindInput.value = initialQuery;
      state.findQuery = initialQuery;
    }
    elFindInput.focus();
    elFindInput.select();
    computeFindMatches(true);
  }

  function closeFind(restoreFocus = true) {
    if (!state.findOpen) return;
    if (state.searchCtrl) {
      try { state.searchCtrl.abort(); } catch {}
      state.searchCtrl = null;
    }
    state.findOpen = false;
    state.findError = '';
    elFindBar.hidden = true;
    elFindInput.classList.remove('is-invalid');
    elFindStat.classList.remove('is-err');
    $a('find').setAttribute('aria-pressed', 'false');
    renderCodeViewport(0);
    if (restoreFocus) $a('find')?.focus({ preventScroll: true });
  }

  // ---------- Go-to-Line ----------
  function openGoto() {
    if (state.findOpen) closeFind(false);
    closeSwitcher(false);
    state.gotoOpen = true;
    elGotoBar.hidden = false;
    $a('goto').setAttribute('aria-pressed', 'true');
    elGotoInput.value = state.hlStart ? String(state.hlStart) : '';
    elGotoInput.focus();
    elGotoInput.select();
  }

  function closeGoto(restoreFocus = true) {
    if (!state.gotoOpen) return;
    state.gotoOpen = false;
    elGotoBar.hidden = true;
    $a('goto').setAttribute('aria-pressed', 'false');
    if (restoreFocus) $a('goto')?.focus({ preventScroll: true });
  }

  function commitGoto() {
    const raw = (elGotoInput.value || '').trim();
    const m = raw.match(/^(\d+)(?:\s*[-:]\s*(\d+))?$/);
    if (!m) return;
    const a = Math.max(1, parseInt(m[1], 10));
    const b = m[2] ? Math.max(a, parseInt(m[2], 10)) : a;
    closeGoto();
    jumpToLine(a, b);
  }

  function jumpToLine(lineNo, endLineNo) {
    const maxL = state.totalLines || state.endLine || 1;
    const target = Math.max(1, Math.min(maxL, Math.floor(Number(lineNo) || 1)));
    const targetEnd = endLineNo ? Math.max(target, Math.min(maxL, Math.floor(Number(endLineNo) || target))) : target;
    state.hlStart = target;
    state.hlEnd = targetEnd;
    updateCurrentPosition(target, targetEnd);
    syncUrlHash();
    if (target >= state.startLine && target <= state.endLine) {
      updateRowHighlightClasses();
      const row = elViewport.querySelector(`.zl-cv-row[data-line="${target}"]`);
      if (row) scrollToLine(target, 'smooth');
      else renderCodeViewport(target);
      announce(`Jumped to line ${target}`);
    } else if (isLiveSource() && state.path) {
      fetchSourceWindow(state.path, target, targetEnd, { keepContext: true });
    }
  }

  // ---------- Query Locator (when opts.query or opts.assignDd provided without line) ----------
  function locateQueryInLines(lines, startLine, query) {
    if (!query || !lines.length) return [];
    const q = String(query).trim();
    if (!q) return [];
    const escaped = q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const wordRe = new RegExp(`(?:^|[^A-Za-z0-9_-])${escaped}(?:$|[^A-Za-z0-9_-])`, 'i');
    const exact = [];
    const substr = [];
    const lowerQ = q.toLowerCase();
    for (let i = 0; i < lines.length; i++) {
      const ln = lines[i] || '';
      if (wordRe.test(ln)) exact.push(startLine + i);
      else if (ln.toLowerCase().includes(lowerQ)) substr.push(startLine + i);
    }
    return exact.length ? exact : substr;
  }

  function locateAssignLine(lines, startLine, ddName, isFixed, analysis) {
    const ddUp = String(ddName || '').trim().toUpperCase();
    if (!ddUp) return 0;
    if (analysis && Array.isArray(analysis.assigns)) {
      const found = analysis.assigns.find((a) => a && String(a.dd || '').toUpperCase() === ddUp && a.line);
      if (found) return Math.max(1, Math.floor(Number(found.line) || 0));
    }
    const fallback = extractFallbackCobolAssigns(lines, startLine, isFixed);
    const hit = fallback.find((a) => a.dd === ddUp);
    return hit ? hit.line : 0;
  }

  // ---------- Data Loading (Live GET /api/source + 304 Reload + Download + Pagination) ----------
  async function apiFetchSource(path, reqOpts, signal) {
    const opts = reqOpts || {};
    let url = '/api/source?path=' + encodeURIComponent(path);
    if (opts.line && opts.line > 0 && !opts.start && !opts.end) {
      url += '&line=' + encodeURIComponent(String(opts.line));
    } else {
      url += '&start=' + encodeURIComponent(String(opts.start || 1))
        + '&end=' + encodeURIComponent(String(opts.end || 5000));
    }
    url += '&outline=' + (opts.outline === false ? '0' : '1');
    const headers = { 'X-Floorplan-Token': String(window.FLOORPLAN_SERVER?.token || '') };
    if (opts.etag) headers['If-None-Match'] = String(opts.etag);
    const resp = await fetch(url, { headers, signal });
    if (resp.status === 304) return { notModified: true };
    const data = await resp.json().catch(() => ({ error: `HTTP ${resp.status}`, code: 'error' }));
    if (!resp.ok) {
      const err = Object.assign(new Error(data.error || `HTTP ${resp.status}`), data, { status: resp.status });
      throw err;
    }
    if (!data.etag && resp.headers && typeof resp.headers.get === 'function') {
      const hdrEtag = resp.headers.get('ETag') || resp.headers.get('etag');
      if (hdrEtag) data.etag = hdrEtag;
    }
    return data;
  }

  function applyLoadedPayload(payload, opts = {}) {
    state.loading = false;
    state.error = null;
    state.offlineExcerpt = null;
    state.offlineSummary = false;
    state.path = payload.path || state.path;
    state.label = payload.name || state.label || state.path.split('/').pop();
    state.lang = detectLang(payload.language, payload.kind, state.path);
    state.kind = payload.kind || '';
    state.encoding = payload.encoding || '';
    state.etag = payload.etag || '';
    state.mtimeMs = Number(payload.mtimeMs) || 0;
    state.inMap = payload.inMap !== false;
    state.totalLines = Number(payload.totalLines) || (payload.lines ? payload.lines.length : 0);
    state.startLine = Number(payload.startLine) || 1;
    state.endLine = Number(payload.endLine) || (state.startLine + (payload.lines ? payload.lines.length : 0) - 1);
    state.hasMore = Boolean(payload.hasMore);
    state.truncated = Boolean(payload.truncated);
    state.lines = Array.isArray(payload.lines) ? payload.lines : [];
    state.isFixedCobol = state.lang === 'COBOL' ? detectFixedCobolFile(state.lines) : false;
    state.analysis = (payload.analysis && typeof payload.analysis === 'object') ? payload.analysis : null;
    state.outline = (Array.isArray(payload.outline) && payload.outline.length)
      ? payload.outline
      : buildFallbackOutline(state.path);

    let jumpLine = opts.line || 0;
    let jumpEnd = opts.endLine || jumpLine;
    if (!jumpLine && state.occLines.length) {
      jumpLine = state.occLines[0];
      jumpEnd = jumpLine;
    }
    const assignDd = opts.assignDd || state.assignDd || '';
    if (!jumpLine && assignDd && state.lang === 'COBOL') {
      const asgLine = locateAssignLine(state.lines, state.startLine, assignDd, state.isFixedCobol, state.analysis);
      if (asgLine) {
        jumpLine = asgLine;
        jumpEnd = asgLine;
      }
    }
    if (!jumpLine && opts.query) {
      const matches = locateQueryInLines(state.lines, state.startLine, opts.query);
      if (matches.length) {
        state.occLines = matches;
        state.occIdx = 0;
        jumpLine = matches[0];
        jumpEnd = jumpLine;
        if (!state.context) state.context = `Search · "${opts.query}"`;
      }
    }
    state.hlStart = jumpLine;
    state.hlEnd = jumpEnd;
    state.selStart = 0;
    state.selEnd = 0;

    upsertTab(state.path, state.label, jumpLine || 1);
    renderHeader();
    renderEgoStrip();
    renderBanners();
    renderOutline();
    if (state.findOpen && state.findQuery && !opts.preserveFind) {
      computeFindMatches(false);
    }
    renderCodeViewport(jumpLine || state.startLine);
    syncUrlHash();
    if (isSourceGitEnabled()) fetchGitDiff(state.path);
    emitCodeLoaded();
    announce(`Opened ${state.label}${jumpLine ? ` at line ${jumpLine}` : ''}`);
  }

  async function fetchSourceWindow(path, targetLine, targetEnd, opts = {}) {
    if (state.fetchCtrl) {
      try { state.fetchCtrl.abort(); } catch {}
    }
    const ctrl = new AbortController();
    state.fetchCtrl = ctrl;
    state.loading = true;

    const reqOpts = targetLine && targetLine > 0
      ? { line: targetLine, outline: true }
      : { start: 1, end: 5000, outline: true };

    elViewport.innerHTML = renderLoadingSkeletonHtml(path);
    try {
      const data = await apiFetchSource(path, reqOpts, ctrl.signal);
      if (state.fetchCtrl !== ctrl) return;
      cacheSet(path, data);
      applyLoadedPayload(data, {
        line: targetLine || 0,
        endLine: targetEnd || targetLine || 0,
        query: opts.query || '',
        assignDd: opts.assignDd || '',
        preserveFind: Boolean(opts.preserveFind),
      });
    } catch (err) {
      if (state.fetchCtrl !== ctrl) return;
      if (err && err.name === 'AbortError') return;
      state.loading = false;
      state.error = err;
      renderHeader();
      renderErrorState(err);
      announce(`Error loading ${path}`);
    }
  }

  async function reloadCurrentFile(manual) {
    if (!isLiveSource() || !state.path || !state.open) return;
    const reqPath = state.path;
    const prevStart = state.startLine || 1;
    const prevEnd = state.hasMore
      ? Math.max(prevStart, state.endLine || (prevStart + 4999))
      : Math.max(prevStart + 4999, state.endLine || 0);
    const prevScrollTop = elViewport.scrollTop;
    const prevScrollLeft = elViewport.scrollLeft || 0;
    const prevVisLine = getVisibleLine();
    const prevSelStart = state.selStart;
    const prevSelEnd = state.selEnd;
    const prevHlStart = state.hlStart;
    const prevHlEnd = state.hlEnd;
    const prevEtag = state.etag || '';

    if (state.fetchCtrl) {
      try { state.fetchCtrl.abort(); } catch {}
    }
    const ctrl = new AbortController();
    state.fetchCtrl = ctrl;
    state.loading = true;
    try {
      const data = await apiFetchSource(
        reqPath,
        { start: prevStart, end: prevEnd, outline: true, etag: prevEtag },
        ctrl.signal
      );
      if (state.fetchCtrl !== ctrl || state.path !== reqPath || !state.open) return;
      state.loading = false;
      if (data && data.notModified) {
        if (manual) {
          if (isSourceGitEnabled()) fetchGitDiff(reqPath);
          SC.toast?.(`${state.label} is up to date`);
          announce(`${state.label} is up to date`);
        }
        return;
      }
      cacheSet(reqPath, data);
      state.error = null;
      state.offlineExcerpt = null;
      state.offlineSummary = false;
      state.lang = detectLang(data.language, data.kind, reqPath);
      state.kind = data.kind || state.kind;
      state.encoding = data.encoding || '';
      state.etag = data.etag || '';
      state.mtimeMs = Number(data.mtimeMs) || 0;
      state.inMap = data.inMap !== false;
      state.totalLines = Number(data.totalLines) || (data.lines ? data.lines.length : 0);
      state.startLine = Number(data.startLine) || 1;
      state.endLine = Number(data.endLine) || (state.startLine + (data.lines ? data.lines.length : 0) - 1);
      state.hasMore = Boolean(data.hasMore);
      state.truncated = Boolean(data.truncated);
      state.lines = Array.isArray(data.lines) ? data.lines : [];
      state.isFixedCobol = state.lang === 'COBOL' ? detectFixedCobolFile(state.lines) : false;
      state.analysis = (data.analysis && typeof data.analysis === 'object') ? data.analysis : null;
      state.outline = (Array.isArray(data.outline) && data.outline.length)
        ? data.outline
        : buildFallbackOutline(reqPath);
      const maxL = state.totalLines || state.endLine || 0;
      state.selStart = prevSelStart && maxL ? Math.min(prevSelStart, maxL) : 0;
      state.selEnd = prevSelEnd && maxL ? Math.min(prevSelEnd, maxL) : 0;
      state.hlStart = prevHlStart && maxL ? Math.min(prevHlStart, maxL) : 0;
      state.hlEnd = prevHlEnd && maxL ? Math.min(prevHlEnd, maxL) : 0;
      renderHeader();
      renderEgoStrip();
      renderBanners();
      renderOutline();
      if (state.findOpen && state.findQuery) computeFindMatches(false);
      const visLine = Math.max(state.startLine, Math.min(state.endLine || state.startLine, prevVisLine));
      renderCodeViewport(visLine);
      elViewport.scrollTop = prevScrollTop;
      if (typeof elViewport.scrollLeft === 'number') elViewport.scrollLeft = prevScrollLeft;
      if (isSourceGitEnabled()) fetchGitDiff(reqPath);
      emitCodeLoaded();
      SC.toast?.(`Reloaded ${state.label}`);
      announce(`Reloaded ${state.label}`);
    } catch (err) {
      if (state.fetchCtrl !== ctrl) return;
      state.loading = false;
      if (err && err.name === 'AbortError') return;
      if (err && (err.status === 404 || err.code === 'not_found')) {
        state.lines = [];
        state.totalLines = 0;
        state.error = { code: 'not_found', error: err.error || 'File not found on disk' };
        renderHeader();
        renderErrorState(state.error);
        announce(`${state.label} was removed from disk`);
      } else if (manual) {
        SC.toast?.(err?.error || `Could not reload ${state.label}`);
      }
    }
  }

  async function downloadCurrentFile() {
    if (!isLiveSource() || !state.path || typeof fetch !== 'function') return;
    const reqPath = state.path;
    const filename = reqPath.split('/').pop() || 'source.txt';
    try {
      const resp = await fetch(
        '/api/source?path=' + encodeURIComponent(reqPath) + '&format=raw',
        { headers: { 'X-Floorplan-Token': String(window.FLOORPLAN_SERVER?.token || '') } }
      );
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const text = await resp.text();
      if (typeof Blob === 'function' && typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
        const blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        if (a.remove) a.remove();
        setTimeout(() => { try { URL.revokeObjectURL(url); } catch {} }, 1000);
      }
      SC.toast?.(`Downloaded ${filename}`);
      announce(`Downloaded ${filename}`);
    } catch (err) {
      SC.toast?.(err?.message || `Could not download ${filename}`);
    }
  }

  window.addEventListener('zl-refresh', (ev) => {
    const st = ev && ev.detail && ev.detail.state;
    if (st && st !== 'idle') return;
    clearCache();
    if (state.open && isLiveSource()) {
      if (state.path) {
        reloadCurrentFile(false);
      }
      if (state.split.open && state.split.path) {
        reloadSplitFile();
      }
    }
  });

  async function loadAdjacentChunk(direction) {
    if (!isLiveSource() || !state.path || state.loading) return;
    const reqPath = state.path;
    const reqStart = direction === 'earlier'
      ? Math.max(1, state.startLine - 2000)
      : state.endLine + 1;
    const reqEnd = direction === 'earlier'
      ? state.startLine - 1
      : Math.min(state.totalLines || (state.endLine + 2000), state.endLine + 2000);
    if (reqEnd < reqStart) return;
    if (state.fetchCtrl) {
      try { state.fetchCtrl.abort(); } catch {}
    }
    const ctrl = new AbortController();
    state.fetchCtrl = ctrl;
    state.loading = true;
    try {
      const chunk = await apiFetchSource(reqPath, { start: reqStart, end: reqEnd, outline: false }, ctrl.signal);
      if (state.fetchCtrl !== ctrl || state.path !== reqPath || !state.open) return;
      const newLines = Array.isArray(chunk.lines) ? chunk.lines : [];
      if (direction === 'earlier') {
        const anchorLine = state.startLine;
        state.lines = newLines.concat(state.lines);
        state.startLine = Number(chunk.startLine) || reqStart;
        state.isFixedCobol = state.lang === 'COBOL' ? detectFixedCobolFile(state.lines) : false;
        const cached = cacheGet(reqPath);
        if (cached) {
          cached.lines = state.lines;
          cached.startLine = state.startLine;
        }
        state.loading = false;
        renderHeader();
        if (state.findOpen && state.findQuery && !state.findRemote) computeLocalFindMatches();
        renderCodeViewport(anchorLine);
      } else {
        const prevScroll = elViewport.scrollTop;
        const prevEndLine = state.endLine;
        state.lines = state.lines.concat(newLines);
        state.endLine = Number(chunk.endLine) || (state.startLine + state.lines.length - 1);
        state.hasMore = Boolean(chunk.hasMore);
        state.isFixedCobol = state.lang === 'COBOL' ? detectFixedCobolFile(state.lines) : false;
        const cached = cacheGet(reqPath);
        if (cached) {
          cached.lines = state.lines;
          cached.endLine = state.endLine;
          cached.hasMore = state.hasMore;
        }
        state.loading = false;
        renderHeader();
        if (state.findOpen && state.findQuery && !state.findRemote) computeLocalFindMatches();
        renderCodeViewport(prevEndLine);
        elViewport.scrollTop = prevScroll;
      }
    } catch (err) {
      if (state.fetchCtrl !== ctrl) return;
      state.loading = false;
      if (err && err.name === 'AbortError') return;
      SC.toast?.(err?.error || 'Could not load additional lines');
    }
  }

  // ---------- Open / Close Entry Points ----------
  let findTimer = 0;
  let drawerCloseTimer = 0;
  let drawerOpenRaf1 = 0;
  let drawerOpenRaf2 = 0;

  function prefersReducedMotion() {
    return Boolean(
      typeof window.matchMedia === 'function'
      && window.matchMedia('(prefers-reduced-motion: reduce)')?.matches
    );
  }

  function cancelDrawerTransition() {
    if (drawerCloseTimer) {
      clearTimeout(drawerCloseTimer);
      drawerCloseTimer = 0;
    }
    if (drawerOpenRaf1 && typeof cancelAnimationFrame === 'function') {
      cancelAnimationFrame(drawerOpenRaf1);
    }
    if (drawerOpenRaf2 && typeof cancelAnimationFrame === 'function') {
      cancelAnimationFrame(drawerOpenRaf2);
    }
    drawerOpenRaf1 = 0;
    drawerOpenRaf2 = 0;
  }

  function finishDrawerHide() {
    if (drawerCloseTimer) {
      clearTimeout(drawerCloseTimer);
      drawerCloseTimer = 0;
    }
    if (!state.open) drawer.hidden = true;
  }

  drawer.addEventListener('transitionend', (ev) => {
    if (ev && ev.target && ev.target !== drawer) return;
    if (ev && ev.propertyName && ev.propertyName !== 'transform') return;
    if (!state.open) finishDrawerHide();
  });

  function open(rawPath, opts = {}, internalOpts = {}) {
    const path = normalizePath(rawPath);
    if (!path) return;
    ensureFileIndex();
    clearTimeout(findTimer);
    if (state.fetchCtrl) {
      try { state.fetchCtrl.abort(); } catch {}
      state.fetchCtrl = null;
      state.loading = false;
    }
    if (state.searchCtrl) {
      try { state.searchCtrl.abort(); } catch {}
      state.searchCtrl = null;
    }
    if (state.gitCtrl) {
      try { state.gitCtrl.abort(); } catch {}
      state.gitCtrl = null;
    }
    closeAnnCard();
    closePopover();
    closeMoreMenu();
    closeSwitcher(false);
    clearCodeSync();
    state.diagramSync = null;
    state.egoExpandIn = false;
    state.egoExpandOut = false;
    state.egoExpandDyn = false;
    if (!internalOpts.preserveContract && state.contract.active && path !== state.contract.leftPath) {
      clearContractState(false);
    }

    const wasOpen = state.open;
    const prevPath = state.path;
    if (!wasOpen || path !== prevPath) {
      state.flowHighlights.clear();
    }
    if (opts.triggerEl && opts.triggerEl.focus) {
      state.prevFocus = opts.triggerEl;
    } else if (!wasOpen && document.activeElement && !drawer.contains(document.activeElement)) {
      state.prevFocus = document.activeElement;
    }

    const normLines = Array.isArray(opts.lines)
      ? [...new Set(opts.lines.map((n) => Math.floor(Number(n))).filter((n) => n >= 1))].sort((a, b) => a - b)
      : [];
    const reqLine = opts.line ? Math.max(1, Math.floor(Number(opts.line))) : (normLines[0] || 0);
    const reqEndLine = reqLine ? Math.max(reqLine, Math.floor(Number(opts.endLine)) || reqLine) : 0;

    // Clear stale file state immediately so mid-load actions never operate on the previous file
    state.open = true;
    state.path = path;
    const fMeta = filesByPath.get(path);
    state.label = opts.label || (fMeta && fMeta.name) || path.split('/').pop() || path;
    state.lang = detectLang(fMeta && fMeta.l, fMeta && fMeta.kind, path);
    state.kind = (fMeta && fMeta.kind) || '';
    state.encoding = '';
    state.etag = '';
    state.mtimeMs = 0;
    state.inMap = Boolean(fMeta) || !isLiveSource();
    state.isFixedCobol = false;
    state.lines = [];
    state.outline = [];
    state.analysis = (opts.analysis && typeof opts.analysis === 'object') ? opts.analysis : null;
    state.peeks.clear();
    state.gitDiff = null;
    state.gitDiffOpen = false;
    state.totalLines = 0;
    state.startLine = 1;
    state.endLine = 0;
    state.hasMore = false;
    state.truncated = false;
    state.offlineExcerpt = null;
    state.offlineSummary = false;
    state.context = opts.context || '';
    state.query = opts.query || '';
    state.assignDd = opts.assignDd || '';
    state.occLines = normLines;
    state.occIdx = normLines.length && reqLine ? Math.max(0, normLines.indexOf(reqLine)) : 0;
    state.hlStart = reqLine;
    state.hlEnd = reqEndLine;
    state.selStart = 0;
    state.selEnd = 0;
    state.error = null;
    state.findMatches = [];
    state.findIdx = -1;
    state.findRemote = false;
    state.findRemoteTruncated = false;
    state.findError = '';
    if (opts.query && !state.findOpen) {
      state.findQuery = String(opts.query);
      elFindInput.value = state.findQuery;
      state.findCase = Boolean(opts.caseSensitive);
      state.findRegex = Boolean(opts.regex);
      $a('find-case')?.setAttribute('aria-pressed', state.findCase ? 'true' : 'false');
      $a('find-regex')?.setAttribute('aria-pressed', state.findRegex ? 'true' : 'false');
    }
    state.annRuleCycle = -1;
    state.annIssueCycle = -1;
    state.annDynCycle = -1;

    if (!internalOpts.fromHistory) {
      pushHistory({
        path,
        line: reqLine,
        endLine: reqEndLine,
        lines: normLines,
        query: state.query,
        assignDd: state.assignDd,
        context: state.context,
        label: state.label,
        embeddedText: opts.embeddedText,
        embeddedLine: opts.embeddedLine,
      });
    }

    cancelDrawerTransition();
    const shouldAnimateOpen = !wasOpen
      && !prefersReducedMotion()
      && typeof getComputedStyle === 'function'
      && typeof requestAnimationFrame === 'function';
    if (shouldAnimateOpen) {
      drawer.classList.remove('is-open');
      drawer.hidden = false;
      applyLayout();
      drawerOpenRaf1 = requestAnimationFrame(() => {
        drawerOpenRaf1 = 0;
        drawerOpenRaf2 = requestAnimationFrame(() => {
          drawerOpenRaf2 = 0;
          if (state.open) drawer.classList.add('is-open');
        });
      });
    } else {
      drawer.hidden = false;
      applyLayout();
      drawer.classList.add('is-open');
    }
    upsertTab(path, state.label, reqLine || 1);
    recordTrailHop(path, state.label, reqLine || 1, internalOpts);
    renderHeader();
    renderEgoStrip();
    renderContractBar();
    renderBanners();
    renderOutline();
    syncUrlHash();

    // Move focus into drawer when first opened or in modal mode
    if (!wasOpen || isModalMode()) {
      requestAnimationFrame(() => {
        if (!drawer.contains(document.activeElement)) {
          elViewport.focus({ preventScroll: true });
        }
      });
    }

    if (isLiveSource()) {
      const cached = cacheGet(path);
      const targetInCached = Boolean(
        cached &&
        (reqLine
          ? (reqLine >= cached.startLine && reqEndLine <= cached.endLine)
          : cached.startLine === 1)
      );
      if (targetInCached) {
        applyLoadedPayload(cached, { line: reqLine, endLine: reqEndLine, query: state.query, assignDd: state.assignDd });
      } else {
        fetchSourceWindow(path, reqLine, reqEndLine, { query: state.query, assignDd: state.assignDd });
      }
      return;
    }

    // Static / Offline fallback
    const excerpt = findEmbeddedExcerpt(path, opts);
    if (excerpt) {
      const exLines = excerpt.text.split(/\r\n|\n|\r/);
      state.offlineExcerpt = excerpt;
      state.offlineSummary = false;
      state.lines = exLines;
      state.startLine = excerpt.startLine;
      state.endLine = excerpt.startLine + exLines.length - 1;
      state.totalLines = (fMeta && fMeta.loc) || exLines.length;
      state.hasMore = false;
      state.truncated = excerpt.truncated;
      state.isFixedCobol = state.lang === 'COBOL' ? detectFixedCobolFile(state.lines) : false;
      state.outline = buildFallbackOutline(path);
      if (!reqLine && state.assignDd && state.lang === 'COBOL') {
        const asgLine = locateAssignLine(state.lines, state.startLine, state.assignDd, state.isFixedCobol, state.analysis);
        if (asgLine) {
          state.hlStart = asgLine;
          state.hlEnd = asgLine;
        }
      }
      if (!state.hlStart && state.query) {
        const matches = locateQueryInLines(state.lines, state.startLine, state.query);
        if (matches.length) {
          state.occLines = matches;
          state.occIdx = 0;
          state.hlStart = matches[0];
          state.hlEnd = matches[0];
        }
      }
      renderHeader();
      renderEgoStrip();
      renderBanners();
      renderOutline();
      renderCodeViewport(state.hlStart || state.startLine);
      syncUrlHash();
      emitCodeLoaded();
      announce(`Opened static excerpt of ${state.label}`);
    } else {
      state.offlineExcerpt = null;
      state.offlineSummary = true;
      state.lines = [];
      state.startLine = 1;
      state.endLine = 0;
      state.totalLines = (fMeta && fMeta.loc) || 0;
      state.hasMore = false;
      state.outline = buildFallbackOutline(path);
      renderHeader();
      renderBanners();
      renderOutline();
      renderOfflineSummary(path);
      announce(`Opened metadata summary for ${state.label}`);
    }
  }

  function close(restoreFocus = true, internalOpts = {}) {
    if (!state.open) return;
    cancelPendingChunks();
    clearTimeout(findTimer);
    clearCodeSync();
    state.diagramSync = null;
    state.flowHighlights.clear();
    if (state.fetchCtrl) {
      try { state.fetchCtrl.abort(); } catch {}
      state.fetchCtrl = null;
    }
    if (state.searchCtrl) {
      try { state.searchCtrl.abort(); } catch {}
      state.searchCtrl = null;
    }
    if (state.gitCtrl) {
      try { state.gitCtrl.abort(); } catch {}
      state.gitCtrl = null;
    }
    closeAnnCard();
    closePopover();
    closeMoreMenu();
    closeSwitcher(false);
    clearContractState(false);
    window.ZL_COBOL_INTEL?.close?.(false);
    if (state.split.open) closeSplit();
    state.loading = false;
    state.open = false;
    state.findOpen = false;
    state.gotoOpen = false;
    state.findError = '';
    elFindBar.hidden = true;
    elGotoBar.hidden = true;
    elFindInput.classList.remove('is-invalid');
    elFindStat.classList.remove('is-err');
    $a('find')?.setAttribute('aria-pressed', 'false');
    $a('goto')?.setAttribute('aria-pressed', 'false');
    cancelDrawerTransition();
    if (state.layout === 'fullscreen') state.layout = state.prevDock || 'right';
    drawer.classList.remove('is-open');
    backdrop.classList.remove('is-open');
    const shouldAnimateClose = !prefersReducedMotion()
      && typeof getComputedStyle === 'function'
      && !drawer.hidden;
    if (shouldAnimateClose) {
      drawerCloseTimer = setTimeout(finishDrawerHide, 240);
    } else {
      drawer.hidden = true;
    }
    syncShellLayout();
    if (!internalOpts || !internalOpts.skipHashSync) syncUrlHash();
    const target = state.prevFocus;
    state.prevFocus = null;
    if (restoreFocus && target && target.isConnected && typeof target.focus === 'function') {
      try { target.focus({ preventScroll: true }); } catch {}
    }
    announce('Closed code viewer');
  }

  function isOpen() {
    return Boolean(state.open);
  }

  // ---------- Keyboard Handling & Focus Trap ----------
  const handledEvents = new WeakSet();

  function handleKeydown(e) {
    if (!state.open || !e) return false;
    if (handledEvents.has(e)) return true;
    // Yield to command palette, engine menu, sequence view, COBOL intel, and workspace code search when open above the docked viewer
    const cmdPal = document.getElementById('zl-cmd-palette');
    if (cmdPal && !cmdPal.hidden) return false;
    const engMenu = document.getElementById('zl-engine-menu');
    if (engMenu && !engMenu.hidden) return false;
    if (window.ZL_SEQUENCE_VIEW?.isOpen?.()) return false;
    if (window.ZL_COBOL_INTEL?.isOpen?.()) return false;
    if (window.ZL_CODE_SEARCH?.isOpen?.()) return false;
    const codeSearchEl = document.getElementById('zl-code-search');
    if (codeSearchEl && !codeSearchEl.hidden) return false;

    const key = e.key || '';
    const lower = key.toLowerCase();
    const mod = e.ctrlKey || e.metaKey;
    // Let global Ctrl/Cmd+K command palette work cleanly
    if (mod && !e.altKey && lower === 'k') return false;
    const focusInDrawer = drawer.contains(document.activeElement);
    const tag = document.activeElement?.tagName || '';
    const inViewerInput = focusInDrawer && /INPUT|TEXTAREA|SELECT/.test(tag);

    // Ctrl/Cmd+Shift+F -> trigger workspace code search
    if (mod && !e.altKey && e.shiftKey && lower === 'f') {
      if (typeof window.ZL_OPEN_CODE_SEARCH === 'function' && !window.ZL_CODE_SEARCH?.isOpen?.()) {
        e.preventDefault();
        e.stopImmediatePropagation();
        handledEvents.add(e);
        triggerRepoSearch();
        return true;
      }
      return false;
    }
    // Ctrl/Cmd+F -> open/focus in-viewer find
    if (mod && !e.altKey && !e.shiftKey && lower === 'f') {
      e.preventDefault();
      e.stopImmediatePropagation();
      handledEvents.add(e);
      openFind();
      return true;
    }
    // Ctrl/Cmd+G -> open/focus go-to-line
    if (mod && !e.altKey && lower === 'g') {
      e.preventDefault();
      e.stopImmediatePropagation();
      handledEvents.add(e);
      openGoto();
      return true;
    }
    // Ctrl/Cmd+P when viewer focused or modal -> quick file switcher
    if (mod && !e.altKey && lower === 'p' && (focusInDrawer || isModalMode())) {
      e.preventDefault();
      e.stopImmediatePropagation();
      handledEvents.add(e);
      if (state.switcherOpen) closeSwitcher(); else openSwitcher();
      return true;
    }
    // Alt+S -> toggle split view
    if (e.altKey && !mod && lower === 's') {
      e.preventDefault();
      e.stopImmediatePropagation();
      handledEvents.add(e);
      toggleSplit();
      return true;
    }
    // Alt+Z -> toggle word wrap
    if (e.altKey && !mod && lower === 'z') {
      e.preventDefault();
      e.stopImmediatePropagation();
      handledEvents.add(e);
      state.wrap = !state.wrap;
      store.set('cv-wrap', state.wrap);
      syncWrapBtn();
      if (state.split.open) renderSplitViewport();
      announce(state.wrap ? 'Word wrap enabled' : 'Word wrap disabled');
      return true;
    }
    // Alt+ArrowLeft / Alt+ArrowRight -> viewer history
    if (e.altKey && !mod && (key === 'ArrowLeft' || key === 'ArrowRight')) {
      e.preventDefault();
      e.stopImmediatePropagation();
      handledEvents.add(e);
      navigateHistory(key === 'ArrowLeft' ? -1 : 1);
      return true;
    }

    // Modal focus trap (fullscreen or mobile)
    if (key === 'Tab' && isModalMode()) {
      const focusables = [...drawer.querySelectorAll(
        'button:not([disabled]):not([hidden]), a[href]:not([hidden]), input:not([disabled]):not([hidden]), [tabindex]:not([tabindex="-1"]):not([hidden])'
      )].filter((el) => el.offsetParent !== null);
      if (focusables.length) {
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (e.shiftKey && (document.activeElement === first || !focusInDrawer)) {
          e.preventDefault();
          e.stopImmediatePropagation();
          handledEvents.add(e);
          last.focus();
          return true;
        }
        if (!e.shiftKey && (document.activeElement === last || !focusInDrawer)) {
          e.preventDefault();
          e.stopImmediatePropagation();
          handledEvents.add(e);
          first.focus();
          return true;
        }
      }
    }

    // Hierarchical Escape: moreMenu -> popover -> annotation card -> switcher -> split picker -> go-to-line -> find -> outline -> exit fullscreen -> close drawer
    if (key === 'Escape') {
      e.preventDefault();
      e.stopImmediatePropagation();
      handledEvents.add(e);
      if (state.moreMenuOpen) {
        closeMoreMenu();
      } else if (state.popoverOpen) {
        closePopover();
      } else if (state.annLine > 0) {
        closeAnnCard();
      } else if (state.switcherOpen) {
        closeSwitcher();
      } else if (state.split.pickerOpen) {
        state.split.pickerOpen = false;
        renderSplitPicker();
      } else if (state.gotoOpen) {
        closeGoto();
      } else if (state.findOpen) {
        closeFind();
      } else if (state.outlineOpen) {
        state.outlineOpen = false;
        renderOutline();
        $a('outline')?.focus({ preventScroll: true });
      } else if (state.layout === 'fullscreen') {
        state.layout = state.prevDock || 'right';
        applyLayout();
        announce('Exited fullscreen');
      } else {
        close(true);
      }
      return true;
    }

    // Prevent map/shell single-key hotkeys from leaking when focus is inside viewer inputs or drawer.
    // Do NOT call stopPropagation() in capture phase so elFindInput / elGotoInput receive Enter/Shift+Enter;
    // the bubble-phase listener on drawer below stops propagation before map-only document/window listeners.
    if (inViewerInput) {
      handledEvents.add(e);
      return true;
    }
    if (focusInDrawer && !mod && !e.altKey) {
      const isSingleHotkey = key === '/' || key === 'Backspace' || key === '+' || key === '-'
        || key === '=' || key === '0' || key === 'ArrowLeft' || key === 'ArrowRight'
        || /^[a-zA-Z]$/.test(key);
      if (isSingleHotkey) {
        handledEvents.add(e);
        return true;
      }
    }
    return false;
  }

  // Bubble-phase isolation so keys handled inside viewer inputs/controls never bubble to map hotkeys
  drawer.addEventListener('keydown', (e) => {
    if (!state.open || !e) return;
    const mod = e.ctrlKey || e.metaKey;
    const key = e.key || '';
    if (mod && !e.altKey && key.toLowerCase() === 'k') return;
    const tag = e.target?.tagName || '';
    if (/INPUT|TEXTAREA|SELECT/.test(tag)) {
      e.stopPropagation();
      return;
    }
    if (!mod && !e.altKey) {
      const isSingleHotkey = key === '/' || key === 'Backspace' || key === '+' || key === '-'
        || key === '=' || key === '0' || key === 'ArrowLeft' || key === 'ArrowRight'
        || /^[a-zA-Z]$/.test(key);
      if (isSingleHotkey) e.stopPropagation();
    }
  });

  // Fallback capture listener in case shell isn't active (e.g. map-only mode); WeakSet prevents double handling
  window.addEventListener('keydown', (e) => { handleKeydown(e); }, true);

  function navigateHistory(delta) {
    const next = state.histIdx + delta;
    if (next < 0 || next >= state.history.length) return;
    state.histIdx = next;
    syncNavButtons();
    const entry = state.history[next];
    open(entry.path, entry, { fromHistory: true });
  }

  // ---------- Event Wiring inside Drawer ----------
  backdrop.addEventListener('click', () => {
    if (state.layout === 'fullscreen') {
      state.layout = state.prevDock || 'right';
      applyLayout();
    } else {
      close(true);
    }
  });

  drawer.addEventListener('click', (e) => {
    // Close open switcher / annotation / popover / more menu when clicking elsewhere inside drawer
    if (state.switcherOpen && !e.target.closest('[data-role="switcher"]') && !e.target.closest('[data-act="switcher"]')) {
      closeSwitcher(false);
    }
    if (state.annLine > 0 && !e.target.closest('[data-role="ann-card"]') && !e.target.closest('[data-ann-line]') && !e.target.closest('[data-act="cycle-rule"]') && !e.target.closest('[data-act="cycle-issue"]') && !e.target.closest('[data-act="next-dyn"]')) {
      closeAnnCard();
    }
    if (state.popoverOpen && !e.target.closest('[data-role="popover"]') && !e.target.closest('[data-para-lens]') && !e.target.closest('[data-cobol-bind-line]')) {
      closePopover();
    }
    if (state.moreMenuOpen && !e.target.closest('[data-role="ftr-more-menu"]') && !e.target.closest('[data-act="ftr-more"]')) {
      closeMoreMenu();
    }

    // Popover caller line jump
    const popJump = e.target.closest('[data-pop-jump-line]');
    if (popJump) {
      const ln = Number(popJump.dataset.popJumpLine) || 1;
      closePopover();
      jumpToLine(ln);
      return;
    }

    // Popover JCL binding open
    const popOpen = e.target.closest('[data-pop-open-path]');
    if (popOpen) {
      const target = popOpen.dataset.popOpenPath;
      const ln = Number(popOpen.dataset.popOpenLine) || 0;
      const dd = popOpen.dataset.popOpenDd || '';
      closePopover();
      if (target) {
        updateCurrentPosition(state.selStart || state.hlStart || 1);
        open(target, { line: ln, query: ln ? '' : dd, context: dd ? `DD ${dd}` : '' });
      }
      return;
    }

    // Paragraph callers & complexity lens click
    const paraLens = e.target.closest('[data-para-lens]');
    if (paraLens) {
      const ln = Number(paraLens.dataset.paraLens) || 0;
      if (ln) openParagraphCallersPopover(ln, paraLens);
      return;
    }

    // Inline COPY / INCLUDE Peek controls
    const peekToggle = e.target.closest('[data-peek-line]');
    if (peekToggle) {
      const ln = Number(peekToggle.dataset.peekLine) || 0;
      const member = peekToggle.dataset.peekMember || '';
      const pPath = peekToggle.dataset.peekPath || '';
      const repAttr = peekToggle.dataset.peekRep || '';
      if (ln && member) {
        togglePeek(ln, member, pPath, Boolean(repAttr), repAttr === '1' ? '' : repAttr);
      }
      return;
    }
    const peekClose = e.target.closest('[data-peek-close]');
    if (peekClose) {
      const ln = Number(peekClose.dataset.peekClose) || 0;
      if (ln && state.peeks.has(ln)) {
        state.peeks.delete(ln);
        syncPeekDom(ln);
      }
      return;
    }
    const peekOpen = e.target.closest('[data-peek-open]');
    if (peekOpen) {
      const target = peekOpen.dataset.peekOpen;
      if (target) {
        updateCurrentPosition(state.selStart || state.hlStart || 1);
        open(target, { context: `Copybook from ${state.label}` });
      }
      return;
    }
    const peekSplit = e.target.closest('[data-peek-split]');
    if (peekSplit) {
      const target = peekSplit.dataset.peekSplit;
      if (target) openSplit(target);
      return;
    }

    // JCL DD -> COBOL ASSIGN TO binding chip click
    const jclBindBtn = e.target.closest('[data-bind-target]');
    if (jclBindBtn) {
      const target = jclBindBtn.dataset.bindTarget;
      const dd = jclBindBtn.dataset.bindDd || '';
      const ctx = jclBindBtn.dataset.bindCtx || '';
      if (target) {
        const rowEl = jclBindBtn.closest('.zl-cv-row');
        const curLn = rowEl ? (Number(rowEl.dataset.line) || 1) : (state.selStart || state.hlStart || 1);
        updateCurrentPosition(curLn, curLn);
        open(target, { query: dd, assignDd: dd, context: ctx });
      }
      return;
    }

    // COBOL ASSIGN TO -> JCL DD binding chip click
    const cblBindBtn = e.target.closest('[data-cobol-bind-line]');
    if (cblBindBtn) {
      const ln = Number(cblBindBtn.dataset.cobolBindLine) || 0;
      if (ln) openCobolBindingsPopover(ln, cblBindBtn);
      return;
    }

    // Inline COBOL boundary Mock pill click
    const mockPill = e.target.closest('[data-mock-line]');
    if (mockPill) {
      triggerMockProgram({
        line: Number(mockPill.dataset.mockLine) || 1,
        boundary: mockPill.dataset.mockBoundary || '',
        target: mockPill.dataset.mockTarget || '',
      });
      return;
    }

    // Split pane picker selection or Relations split button
    const splitPickItem = e.target.closest('[data-split-pick-path]');
    if (splitPickItem) {
      const target = splitPickItem.dataset.splitPickPath;
      if (target) openSplit(target);
      return;
    }
    const splitRelBtn = e.target.closest('[data-split-path]');
    if (splitRelBtn) {
      const target = splitRelBtn.dataset.splitPath;
      if (target) openSplit(target);
      return;
    }

    // Side-strip tab switch (Outline | Relations)
    const sideTabBtn = e.target.closest('[data-side-tab]');
    if (sideTabBtn) {
      const nextTab = sideTabBtn.dataset.sideTab;
      if (nextTab === 'outline' || nextTab === 'relations') {
        state.sideTab = nextTab;
        elOutlineFilter.value = '';
        renderOutline();
      }
      return;
    }

    // Quick File Switcher item click
    const swItem = e.target.closest('[data-sw-path]');
    if (swItem) {
      const target = swItem.dataset.swPath;
      closeSwitcher(false);
      if (target && target !== state.path) {
        updateCurrentPosition(state.selStart || state.hlStart || 1);
        open(target);
      }
      return;
    }

    // Gutter annotation marker click
    const annBtn = e.target.closest('[data-ann-line]');
    if (annBtn) {
      const ln = Number(annBtn.dataset.annLine) || 0;
      if (ln === state.annLine) closeAnnCard();
      else openAnnCard(ln, annBtn);
      return;
    }

    // Navigation trail hop click
    const trailHop = e.target.closest('[data-trail-idx]');
    if (trailHop) {
      jumpToTrailHop(trailHop.dataset.trailIdx);
      return;
    }

    // Ego / Neighborhood inline ↔ contract split button click
    const egoContractBtn = e.target.closest('[data-ego-contract-path]');
    if (egoContractBtn) {
      const nbPath = egoContractBtn.dataset.egoContractPath;
      const side = egoContractBtn.dataset.egoContractSide || 'out';
      const rawKind = egoContractBtn.dataset.egoContractKind || 'auto';
      const kind = (rawKind === 'call' || rawKind === 'jcl' || rawKind === 'copy' || rawKind === 'data') ? rawKind : 'auto';
      const target = egoContractBtn.dataset.egoContractTarget || '';
      const ln = Number(egoContractBtn.dataset.egoContractLine) || 0;
      if (nbPath && state.path) {
        const leftPath = side === 'in' ? nbPath : state.path;
        const rightPath = side === 'in' ? state.path : nbPath;
        const spec = { leftPath, rightPath, kind, target, leftLine: ln || 0, rightLine: 0, triggerEl: egoContractBtn };
        if (typeof window.ZL_OPEN_CONTRACT === 'function') window.ZL_OPEN_CONTRACT(spec);
        else openContract(spec);
      }
      return;
    }

    // Ego / Neighborhood neighbor chip click (Shift+Click opens Contract Split)
    const egoChip = e.target.closest('[data-ego-path]');
    if (egoChip) {
      const nbPath = egoChip.dataset.egoPath;
      const side = egoChip.dataset.egoSide || 'out';
      const rawKind = egoChip.dataset.egoKind || 'auto';
      const kind = (rawKind === 'call' || rawKind === 'jcl' || rawKind === 'copy' || rawKind === 'data') ? rawKind : 'auto';
      const target = egoChip.dataset.egoTarget || '';
      const ln = Number(egoChip.dataset.egoLine) || 0;
      if (nbPath) {
        if (e.shiftKey && state.path) {
          const leftPath = side === 'in' ? nbPath : state.path;
          const rightPath = side === 'in' ? state.path : nbPath;
          const spec = { leftPath, rightPath, kind, target, leftLine: ln || 0, rightLine: 0, triggerEl: egoChip };
          if (typeof window.ZL_OPEN_CONTRACT === 'function') window.ZL_OPEN_CONTRACT(spec);
          else openContract(spec);
        } else {
          updateCurrentPosition(state.selStart || state.hlStart || 1);
          open(nbPath, { line: side === 'in' ? ln : 0, context: `Neighbor of ${state.label}` });
        }
      }
      return;
    }

    const actEl = e.target.closest('[data-act]');
    if (actEl) {
      const act = actEl.dataset.act;
      if (state.moreMenuOpen && act !== 'ftr-more') closeMoreMenu();
      if (act === 'close') close(true);
      else if (act === 'back') navigateHistory(-1);
      else if (act === 'fwd') navigateHistory(1);
      else if (act === 'switcher') { if (state.switcherOpen) closeSwitcher(); else openSwitcher(); }
      else if (act === 'reload') reloadCurrentFile(true);
      else if (act === 'download') downloadCurrentFile();
      else if (act === 'ann-close') closeAnnCard();
      else if (act === 'popover-close') closePopover();
      else if (act === 'ftr-more') toggleMoreMenu();
      else if (act === 'font-dec') setFontSize(state.fontSize - 1);
      else if (act === 'font-inc') setFontSize(state.fontSize + 1);
      else if (act === 'neighborhood') toggleNeighborhood();
      else if (act === 'ego-more-in') { state.egoExpandIn = !state.egoExpandIn; renderEgoStrip(); }
      else if (act === 'ego-more-out') { state.egoExpandOut = !state.egoExpandOut; renderEgoStrip(); }
      else if (act === 'ego-more-dyn') { state.egoExpandDyn = !state.egoExpandDyn; renderEgoStrip(); }
      else if (act === 'para-tree') { window.ZL_COBOL_INTEL?.openParaTree?.({ triggerEl: actEl }); }
      else if (act === 'data-flow') { window.ZL_COBOL_INTEL?.openDataFlow?.('', { triggerEl: actEl }); }
      else if (act === 'sequence') {
        if (typeof window.ZL_OPEN_SEQUENCE === 'function' && state.path) {
          window.ZL_OPEN_SEQUENCE({
            path: state.path,
            name: state.label,
            language: state.lang,
            kind: state.kind,
            triggerEl: actEl,
          });
        }
      } else if (act === 'contract-swap') swapSplitWithPrimary();
      else if (act === 'contract-exit') clearContractState(true);
      else if (act === 'contract-focus-left') {
        if (state.contract.leftLine > 0) jumpToLine(state.contract.leftLine);
      } else if (act === 'contract-focus-right') {
        if (state.contract.rightLine > 0) scrollSplitToLine(state.contract.rightLine, 'smooth');
      } else if (act === 'split') toggleSplit();
      else if (act === 'split-pick') {
        state.split.pickerOpen = !state.split.pickerOpen;
        if (state.split.pickerOpen && elSplitPickerInput) elSplitPickerInput.value = '';
        renderSplitPicker();
        if (state.split.pickerOpen) elSplitPickerInput?.focus?.();
      } else if (act === 'split-swap') swapSplitWithPrimary();
      else if (act === 'split-close') closeSplit();
      else if (act === 'ask') triggerAskSelection();
      else if (act === 'mock-prog') triggerMockProgram();
      else if (act === 'search-repo') triggerRepoSearch(actEl);
      else if (act === 'toggle-diff') {
        const prevTop = elViewport.scrollTop;
        const prevLeft = elViewport.scrollLeft || 0;
        const visLine = getVisibleLine();
        state.gitDiffOpen = !state.gitDiffOpen;
        renderHeader();
        renderCodeViewport(visLine);
        elViewport.scrollTop = prevTop;
        if (typeof elViewport.scrollLeft === 'number') elViewport.scrollLeft = prevLeft;
        announce(state.gitDiffOpen ? 'Expanded inline git diff' : 'Collapsed inline git diff');
      } else if (act === 'cycle-rule') {
        const ann = buildLineAnnotations(state.path);
        if (ann.ruleLines.length) {
          state.annRuleCycle = (state.annRuleCycle + 1) % ann.ruleLines.length;
          const ln = ann.ruleLines[state.annRuleCycle];
          jumpToLine(ln);
          openAnnCard(ln, elViewport.querySelector(`[data-ann-line="${ln}"]`));
        }
      } else if (act === 'cycle-issue') {
        const ann = buildLineAnnotations(state.path);
        if (ann.issueLines.length) {
          state.annIssueCycle = (state.annIssueCycle + 1) % ann.issueLines.length;
          const ln = ann.issueLines[state.annIssueCycle];
          jumpToLine(ln);
          openAnnCard(ln, elViewport.querySelector(`[data-ann-line="${ln}"]`));
        }
      } else if (act === 'next-dyn') {
        const ann = buildLineAnnotations(state.path);
        if (ann.dynLines.length) {
          state.annDynCycle = (state.annDynCycle + 1) % ann.dynLines.length;
          const ln = ann.dynLines[state.annDynCycle];
          jumpToLine(ln);
          openAnnCard(ln, elViewport.querySelector(`[data-ann-line="${ln}"]`));
        }
      } else if (act === 'find') { if (state.findOpen) closeFind(); else openFind(); }
      else if (act === 'find-close') closeFind();
      else if (act === 'find-next') stepFind(1);
      else if (act === 'find-prev') stepFind(-1);
      else if (act === 'find-case') {
        state.findCase = !state.findCase;
        actEl.setAttribute('aria-pressed', state.findCase ? 'true' : 'false');
        computeFindMatches(true);
      } else if (act === 'find-regex') {
        state.findRegex = !state.findRegex;
        actEl.setAttribute('aria-pressed', state.findRegex ? 'true' : 'false');
        computeFindMatches(true);
      } else if (act === 'goto') { if (state.gotoOpen) closeGoto(); else openGoto(); }
      else if (act === 'goto-close') closeGoto();
      else if (act === 'goto-go') commitGoto();
      else if (act === 'outline') {
        state.outlineOpen = !state.outlineOpen;
        renderOutline();
        if (state.outlineOpen && state.outline.length > 10) elOutlineFilter.focus();
      } else if (act === 'wrap') {
        state.wrap = !state.wrap;
        store.set('cv-wrap', state.wrap);
        syncWrapBtn();
        if (state.split.open) renderSplitViewport();
      } else if (act === 'cols') {
        state.colGuidesPref = !colGuidesActive();
        store.set('cv-col-guides', state.colGuidesPref);
        syncColGuidesBtn();
      } else if (act === 'dock-right') {
        state.layout = 'right';
        state.prevDock = 'right';
        store.set('cv-dock', 'right');
        applyLayout();
      } else if (act === 'dock-bottom') {
        state.layout = 'bottom';
        state.prevDock = 'bottom';
        store.set('cv-dock', 'bottom');
        applyLayout();
      } else if (act === 'fullscreen') {
        if (state.layout === 'fullscreen') {
          state.layout = state.prevDock || 'right';
        } else {
          state.prevDock = state.layout;
          state.layout = 'fullscreen';
        }
        applyLayout();
      } else if (act === 'occ-prev' || act === 'occ-next') {
        if (state.occLines.length > 1) {
          const d = act === 'occ-next' ? 1 : -1;
          state.occIdx = (state.occIdx + d + state.occLines.length) % state.occLines.length;
          renderBanners();
          jumpToLine(state.occLines[state.occIdx]);
        }
      } else if (act === 'copy-code') {
        if (!state.lines.length) return;
        let text;
        let desc;
        if (state.selStart > 0) {
          const a = Math.min(state.selStart, state.selEnd || state.selStart);
          const b = Math.max(state.selStart, state.selEnd || state.selStart);
          const sIdx = Math.max(0, a - state.startLine);
          const eIdx = Math.min(state.lines.length, b - state.startLine + 1);
          text = state.lines.slice(sIdx, eIdx).join('\n');
          desc = a === b ? `Copied line ${a}` : `Copied lines ${a}–${b}`;
        } else {
          text = state.lines.join('\n');
          desc = `Copied ${state.lines.length} lines`;
        }
        copyText(text).then((ok) => { if (ok) { SC.toast?.(desc); announce(desc); } });
      } else if (act === 'copy-path') {
        let p = state.path;
        if (state.selStart > 0) {
          const a = Math.min(state.selStart, state.selEnd || state.selStart);
          const b = Math.max(state.selStart, state.selEnd || state.selStart);
          p += a === b ? `:${a}` : `:${a}-${b}`;
        } else if (state.hlStart > 0) {
          p += `:${state.hlStart}`;
        }
        copyText(p).then((ok) => { if (ok) { SC.toast?.(`Copied ${p}`); announce(`Copied ${p}`); } });
      } else if (act === 'copy-link') {
        const url = getDeepLink();
        copyText(url).then((ok) => { if (ok) { SC.toast?.('Copied deep link'); announce('Copied deep link'); } });
      } else if (act === 'copy-serve') {
        const cmd = actEl.dataset?.cmd || 'lu floorplan serve --code-viewer';
        copyText(cmd).then((ok) => { if (ok) { SC.toast?.(`Copied "${cmd}"`); announce('Copied serve command'); } });
      } else if (act === 'reload-page') {
        try { window.location?.reload?.(); } catch {}
      } else if (act === 'load-earlier') {
        loadAdjacentChunk('earlier');
      } else if (act === 'load-more') {
        loadAdjacentChunk('more');
      } else if (act === 'retry') {
        fetchSourceWindow(state.path, state.hlStart || 0, state.hlEnd || 0, { query: state.query });
      }
      return;
    }

    // Tab close
    const tabClose = e.target.closest('[data-tab-close]');
    if (tabClose) {
      e.stopPropagation();
      const closePath = tabClose.dataset.tabClose;
      const idx = state.tabs.findIndex((t) => t.path === closePath);
      if (idx !== -1) {
        state.tabs.splice(idx, 1);
        if (closePath === state.path) {
          const next = state.tabs[idx] || state.tabs[idx - 1];
          if (next) open(next.path, { line: next.line });
          else close(true);
        } else {
          renderTabs();
        }
      }
      return;
    }

    // Tab switch
    const tabEl = e.target.closest('[data-tab-path]');
    if (tabEl) {
      const p = tabEl.dataset.tabPath;
      const tab = state.tabs.find((t) => t.path === p);
      if (p && p !== state.path) {
        updateCurrentPosition(state.selStart || state.hlStart || 1);
        open(p, { line: tab?.line || 0 });
      }
      return;
    }

    // Outline or Relations line-chip click
    const outBtn = e.target.closest('[data-jump-line]');
    if (outBtn) {
      const ln = Number(outBtn.dataset.jumpLine) || 1;
      if (isMobile()) { state.outlineOpen = false; renderOutline(); }
      jumpToLine(ln);
      return;
    }

    // Cross-reference jump inside code, split pane, Relations tab, or offline metadata
    const xref = e.target.closest('[data-xref-path]');
    if (xref) {
      const target = xref.dataset.xrefPath;
      const targetLine = Number(xref.dataset.xrefLine) || 0;
      if (target) {
        if (xref.closest && xref.closest('[data-role="split-viewport"]')) {
          openSplit(target, { line: targetLine || 0 });
          return;
        }
        const rowEl = xref.closest('.zl-cv-row');
        const curLn = rowEl ? (Number(rowEl.dataset.line) || 1) : (state.selStart || state.hlStart || 1);
        updateCurrentPosition(curLn, curLn);
        open(target, { line: targetLine || 0, context: `Referenced from ${state.label}` });
      }
      return;
    }

    // Line number click / Shift+Click range selection
    const lnBtn = e.target.closest('[data-ln]');
    if (lnBtn) {
      const ln = Number(lnBtn.dataset.ln) || 1;
      if (e.shiftKey && state.selStart > 0) {
        state.selEnd = ln;
      } else if (state.selStart === ln && state.selEnd === ln) {
        state.selStart = 0;
        state.selEnd = 0;
      } else {
        state.selStart = ln;
        state.selEnd = ln;
      }
      updateRowHighlightClasses();
      const rawLine = state.lines[ln - state.startLine];
      const parsed = rawLine ? parseLineSyncTarget(rawLine, state.lang, state.path, state.isFixedCobol, ln) : null;
      if (parsed) emitCodeSync({ active: true, sourcePath: state.path, line: ln, ...parsed });
      return;
    }

    // Code line click -> immediate Code -> Diagram sync
    const codeRow = e.target.closest('.zl-cv-row[data-line]');
    if (codeRow) {
      const ln = Number(codeRow.dataset.line || (codeRow.getAttribute && codeRow.getAttribute('data-line'))) || 0;
      const rawLine = ln >= state.startLine ? state.lines[ln - state.startLine] : '';
      const parsed = rawLine ? parseLineSyncTarget(rawLine, state.lang, state.path, state.isFixedCobol, ln) : null;
      if (parsed) {
        clearTimeout(codeSyncHoverTimer);
        codeSyncHoverTimer = 0;
        emitCodeSync({ active: true, sourcePath: state.path, line: ln, ...parsed });
      } else {
        clearCodeSync();
      }
    }
  });

  // Code -> Diagram live hover sync (60ms debounced on elViewport, cleared on mouseleave)
  elViewport.addEventListener('mouseover', (e) => {
    if (!state.open || !state.lines.length) return;
    const rowEl = e.target && e.target.closest ? e.target.closest('.zl-cv-row[data-line]') : null;
    if (!rowEl) return;
    const ln = Number(rowEl.dataset?.line || (rowEl.getAttribute && rowEl.getAttribute('data-line'))) || 0;
    if (!ln) return;
    clearTimeout(codeSyncHoverTimer);
    codeSyncHoverTimer = setTimeout(() => {
      codeSyncHoverTimer = 0;
      if (!state.open || !state.lines.length) return;
      const rawLine = ln >= state.startLine ? state.lines[ln - state.startLine] : '';
      const parsed = rawLine ? parseLineSyncTarget(rawLine, state.lang, state.path, state.isFixedCobol, ln) : null;
      if (parsed) {
        emitCodeSync({ active: true, sourcePath: state.path, line: ln, ...parsed });
      } else {
        clearCodeSync();
      }
    }, 60);
  });

  elViewport.addEventListener('mouseleave', () => {
    clearCodeSync();
  });

  // Keyboard navigation (ArrowLeft/ArrowRight/Home/End) for accessible role="tab" buttons
  elTabs.addEventListener('keydown', (e) => {
    const tabBtns = [...elTabs.querySelectorAll('[role="tab"][data-tab-path]')];
    if (!tabBtns.length) return;
    const curIdx = tabBtns.indexOf(e.target.closest('[role="tab"][data-tab-path]'));
    if (curIdx === -1) return;
    let nextIdx = -1;
    if (e.key === 'ArrowRight') nextIdx = (curIdx + 1) % tabBtns.length;
    else if (e.key === 'ArrowLeft') nextIdx = (curIdx - 1 + tabBtns.length) % tabBtns.length;
    else if (e.key === 'Home') nextIdx = 0;
    else if (e.key === 'End') nextIdx = tabBtns.length - 1;
    if (nextIdx >= 0) {
      e.preventDefault();
      const targetBtn = tabBtns[nextIdx];
      const p = targetBtn.dataset.tabPath;
      const tab = state.tabs.find((t) => t.path === p);
      if (p && p !== state.path) {
        updateCurrentPosition(state.selStart || state.hlStart || 1);
        open(p, { line: tab?.line || 0 });
      }
      const nextDom = [...elTabs.querySelectorAll('[role="tab"][data-tab-path]')].find((b) => b.dataset.tabPath === p) || targetBtn;
      nextDom?.focus?.();
    }
  });

  // Quick File Switcher input & keyboard navigation
  elSwitcherInput.addEventListener('input', () => {
    state.switcherIdx = 0;
    renderSwitcherList();
  });
  elSwitcherInput.addEventListener('keydown', (e) => {
    const n = state.switcherItems.length;
    if (e.key === 'ArrowDown' && n > 0) {
      e.preventDefault();
      state.switcherIdx = (state.switcherIdx + 1) % n;
      renderSwitcherList();
    } else if (e.key === 'ArrowUp' && n > 0) {
      e.preventDefault();
      state.switcherIdx = (state.switcherIdx - 1 + n) % n;
      renderSwitcherList();
    } else if (e.key === 'Enter' && n > 0) {
      e.preventDefault();
      const chosen = state.switcherItems[state.switcherIdx] || state.switcherItems[0];
      closeSwitcher(false);
      if (chosen && chosen.p && chosen.p !== state.path) {
        updateCurrentPosition(state.selStart || state.hlStart || 1);
        open(chosen.p);
      }
    }
  });

  // Split pane file picker filter & Enter selection
  if (elSplitPickerInput) {
    elSplitPickerInput.addEventListener('input', () => renderSplitPicker());
    elSplitPickerInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && state.split.pickerItems.length > 0) {
        e.preventDefault();
        const chosen = state.split.pickerItems[0];
        if (chosen && chosen.f && chosen.f.p) openSplit(chosen.f.p);
      }
    });
  }

  // Find input live search
  elFindInput.addEventListener('input', () => {
    state.findQuery = elFindInput.value;
    clearTimeout(findTimer);
    findTimer = setTimeout(() => {
      computeFindMatches(true);
    }, 60);
  });
  elFindInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      stepFind(e.shiftKey ? -1 : 1);
    }
  });

  // Go-to-line input
  elGotoInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      commitGoto();
    }
  });

  // Outline / Relations filter
  elOutlineFilter.addEventListener('input', () => renderOutline());

  // Re-evaluate modal & shell layout state on viewport resize
  window.addEventListener('resize', () => { if (state.open) applyLayout(); });

  // ---------- Map Integration: SC.addPanelSection, SC.on('panel'), #ask-sheet & #ctxmenu ----------
  function resolveMapItemSource(rawId) {
    if (typeof rawId !== 'string') return null;
    const id = rawId.startsWith('x:') ? rawId.replace(/^x:(in|out):/, '')
      : rawId.startsWith('m:') ? 'f:' + rawId.slice(2) : rawId;
    const info = SC.info ? SC.info(id) : null;
    if (!info) return null;
    if ((info.type === 'file' || info.type === 'module') && info.f && info.f.p) {
      return { path: info.f.p, line: 1, label: info.f.name || info.name, context: '' };
    }
    if (info.type === 'route' && info.r && info.r.f) {
      return {
        path: info.r.f,
        line: Number(info.r.l) || 1,
        label: info.f?.name || info.r.f.split('/').pop(),
        context: `Route · ${info.r.m || ''} ${info.r.p || ''}`.trim(),
      };
    }
    if (info.type === 'symbol' && info.f && info.f.p && info.s) {
      const ln = Number(info.s[2]) || 1;
      return {
        path: info.f.p,
        line: ln,
        label: info.f.name || info.f.p.split('/').pop(),
        context: `Symbol · ${info.s[0]} · L${ln}`,
      };
    }
    return null;
  }

  function resolveEditorHref(href) {
    const raw = String(href || '').trim();
    const mProto = raw.match(/^(?:vscode(?:-[a-z]+)?|cursor):\/\/file\/(.+)$/i);
    if (!mProto) return null;
    let body = mProto[1];
    try { body = decodeURIComponent(body); } catch {}
    let line = 1;
    const mLine = body.match(/:(\d+)(?::\d+)?$/);
    if (mLine) {
      line = Math.max(1, parseInt(mLine[1], 10) || 1);
      body = body.slice(0, mLine.index);
    }
    const cleanBody = body.replace(/\\/g, '/').replace(/^\/+/, '');
    const G = getGraph();
    const root = String((G.meta && G.meta.root) || '').replace(/\\/g, '/').replace(/^\/+/, '').replace(/\/+$/, '');
    let rel = '';
    if (root && cleanBody.startsWith(root + '/')) {
      rel = normalizePath(cleanBody.slice(root.length + 1));
    }
    ensureFileIndex();
    if (!rel) {
      for (const fp of filesByPath.keys()) {
        if (cleanBody === fp || cleanBody.endsWith('/' + fp)) {
          rel = fp;
          break;
        }
      }
    }
    if (!rel || rel.startsWith('/') || rel.split('/').includes('..')) return null;
    return { path: rel, line };
  }

  function decodeBasicEntities(s) {
    return String(s || '')
      .replace(/&lt;/g, '<')
      .replace(/&gt;/g, '>')
      .replace(/&quot;/g, '"')
      .replace(/&#39;/g, "'")
      .replace(/&amp;/g, '&');
  }

  function ensurePanelDelegatedClick(panelEl) {
    if (!panelEl || panelEl.dataset.cvClickBound) return;
    panelEl.dataset.cvClickBound = '1';
    panelEl.addEventListener('click', (ev) => {
      const btn = ev.target && ev.target.closest ? ev.target.closest('[data-cv-path]') : null;
      if (!btn) return;
      ev.preventDefault();
      ev.stopPropagation();
      const p = btn.dataset.cvPath;
      const ln = Number(btn.dataset.cvLine) || 0;
      const ctx = btn.dataset.cvCtx || '';
      if (p) open(p, { line: ln || 0, context: ctx, triggerEl: btn });
    });
  }

  function enhancePanel(panelEl, ev) {
    if (!panelEl) return;
    ensureFileIndex();
    ensurePanelDelegatedClick(panelEl);
    const selSrc = ev && ev.selected ? resolveMapItemSource(ev.selected) : null;

    // 1. Intercept vscode:// links in #panel so they open ZL_OPEN_CODE when path resolves
    panelEl.querySelectorAll('a[href^="vscode://"], a[href^="vscode-insiders://"], a[href^="cursor://"]').forEach((a) => {
      if (a.dataset.cvHooked) return;
      const resolved = resolveEditorHref(a.getAttribute('href')) || selSrc;
      if (!resolved || !resolved.path) return;
      a.dataset.cvHooked = '1';
      a.dataset.cvPath = resolved.path;
      a.dataset.cvLine = String(resolved.line || 1);
      a.title = `Open ${resolved.path}${resolved.line > 1 ? ':' + resolved.line : ''} in code viewer`;
    });

    // 2. Turn Map Health .hc-w file:line entries into clickable ZL_OPEN_CODE buttons
    panelEl.querySelectorAll('.hc-w').forEach((el) => {
      if (el.dataset.cvHooked) return;
      el.dataset.cvHooked = '1';
      const parts = String(el.innerHTML || '').split(/<br\s*\/?>/i);
      const next = parts.map((seg) => {
        const plain = decodeBasicEntities(seg.replace(/<[^>]+>/g, '')).trim();
        if (!plain || /^\+\d+\s+more$/i.test(plain)) return seg;
        const m = plain.match(/^(.+?)(?::(\d+))?$/);
        if (!m) return seg;
        const cand = normalizePath(m[1]);
        const ln = m[2] ? Math.max(1, parseInt(m[2], 10) || 1) : 1;
        if (!cand || (!filesByPath.has(cand) && !cand.includes('/') && !cand.includes('.'))) return seg;
        return `<button type="button" class="zl-cv-panel-link" data-cv-path="${hk(cand)}" data-cv-line="${ln}" data-cv-ctx="Health finding" title="View ${hk(cand)}${ln > 1 ? ':' + ln : ''}">${h(plain)}</button>`;
      });
      el.innerHTML = next.join('<br>');
    });

    // 3. Subtle source buttons on Exports L<n> rows & edgePanel Files involved rows
    panelEl.querySelectorAll('.sec').forEach((sec) => {
      const heading = sec.querySelector('h3');
      const title = (heading && heading.textContent || '').trim();
      if (selSrc && selSrc.path && /^Exports\b/i.test(title)) {
        sec.querySelectorAll('.row').forEach((row) => {
          if (row.dataset.cvHooked) return;
          const rc = row.querySelector('.rc');
          const m = rc && String(rc.textContent || '').match(/\bL(\d+)\b/);
          if (!m) return;
          row.dataset.cvHooked = '1';
          const ln = parseInt(m[1], 10) || 1;
          const symName = (row.querySelector('.rn')?.textContent || '').trim();
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'zl-cv-mini-btn';
          btn.dataset.cvPath = selSrc.path;
          btn.dataset.cvLine = String(ln);
          btn.dataset.cvCtx = symName ? `Export · ${symName} · L${ln}` : `Export · L${ln}`;
          btn.title = `View source at L${ln}`;
          btn.setAttribute('aria-label', `View source at line ${ln}`);
          btn.innerHTML = ICO.code;
          row.appendChild(btn);
        });
      } else if (/^Files involved\b/i.test(title)) {
        sec.querySelectorAll('.row[data-go]').forEach((row) => {
          if (row.dataset.cvHooked) return;
          const goId = row.dataset.go || '';
          if (!goId.startsWith('f:') && !goId.startsWith('m:')) return;
          row.dataset.cvHooked = '1';
          const p = normalizePath(goId);
          if (!p) return;
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'zl-cv-mini-btn';
          btn.dataset.cvPath = p;
          btn.dataset.cvLine = '1';
          btn.title = `View source of ${p}`;
          btn.setAttribute('aria-label', `View source of ${p}`);
          btn.innerHTML = ICO.code;
          row.appendChild(btn);
        });
      }
    });

    // 4. Wire answerPanel [data-ref] chips (f: opens source directly + inline icon; n: reveals on map)
    panelEl.querySelectorAll('.md [data-ref], .pd [data-ref]').forEach((chip) => {
      if (chip.dataset.cvHooked) return;
      chip.dataset.cvHooked = '1';
      const refId = chip.dataset.ref || '';
      if (refId.startsWith('f:') || refId.startsWith('m:')) {
        const p = normalizePath(refId);
        if (!p) return;
        chip.dataset.cvPath = p;
        chip.dataset.cvLine = '1';
        chip.title = `Open ${p} in code viewer`;
      } else if (refId && typeof SC.reveal === 'function') {
        chip.addEventListener('click', (cev) => {
          cev.preventDefault();
          SC.reveal(refId);
        });
      }
    });
  }

  function enhanceAskSheet(sheetEl) {
    if (!sheetEl) return;
    ensurePanelDelegatedClick(sheetEl);
    sheetEl.querySelectorAll('[data-ref]').forEach((chip) => {
      if (chip.dataset.cvHooked) return;
      const refId = chip.dataset.ref || '';
      if (!refId.startsWith('f:') && !refId.startsWith('m:')) return;
      const p = normalizePath(refId);
      if (!p) return;
      chip.dataset.cvHooked = '1';
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'zl-cv-ref-code';
      btn.dataset.cvPath = p;
      btn.dataset.cvLine = '1';
      btn.title = `View source of ${p}`;
      btn.setAttribute('aria-label', `View source of ${p}`);
      btn.innerHTML = ICO.code;
      chip.appendChild(btn);
    });
  }

  if (typeof SC.on === 'function') {
    SC.on('panel', (ev) => {
      const panelEl = document.getElementById('panel');
      if (panelEl) enhancePanel(panelEl, ev);
    });
  }

  const askSheetEl = document.getElementById('ask-sheet');
  if (askSheetEl && typeof MutationObserver === 'function') {
    enhanceAskSheet(askSheetEl);
    const askObs = new MutationObserver(() => enhanceAskSheet(askSheetEl));
    askObs.observe(askSheetEl, { childList: true, subtree: true });
  }

  if (typeof SC.addPanelSection === 'function') {
    SC.addPanelSection('item', (target) => {
      const resolved = resolveMapItemSource(target);
      if (!resolved) return null;
      const lineHint = resolved.line > 1 ? ` · L${resolved.line}` : '';
      return {
        top: true,
        html: `<div class="zl-cv-panel-bar"><button type="button" class="zl-cv-panel-btn" data-cv-open="1">${ICO.code}<span>View source${h(lineHint)}</span></button></div>`,
        bind(el) {
          const btn = el && el.querySelector('[data-cv-open]');
          if (!btn) return;
          btn.addEventListener('click', (ev) => {
            ev.preventDefault();
            ev.stopPropagation();
            open(resolved.path, {
              line: resolved.line,
              label: resolved.label,
              context: resolved.context,
              triggerEl: btn,
            });
          });
        },
      };
    });
  }

  // Track right-clicked SVG map card via SC.state.chipEls and append "View source" to #ctxmenu
  let lastCtxTarget = null;
  document.addEventListener('contextmenu', (ev) => {
    lastCtxTarget = null;
    const nodeG = ev.target && ev.target.closest ? ev.target.closest('g.node') : null;
    if (!nodeG || !SC.state || !SC.state.chipEls) return;
    for (const [id, g] of SC.state.chipEls.entries()) {
      if (g === nodeG) {
        lastCtxTarget = resolveMapItemSource(id);
        break;
      }
    }
  }, true);

  const ctxMenuEl = document.getElementById('ctxmenu');
  if (ctxMenuEl && typeof MutationObserver === 'function') {
    const injectCtxItem = () => {
      if (ctxMenuEl.hidden || !lastCtxTarget) return;
      if (ctxMenuEl.querySelector('.zl-cv-ctx-btn')) return;
      const target = lastCtxTarget;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'mi zl-cv-ctx-btn';
      btn.innerHTML = `<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>`
        + `<span>View source</span>`
        + (target.line > 1 ? `<span class="hint">L${target.line}</span>` : '');
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        SC.closeMenus?.();
        open(target.path, {
          line: target.line,
          label: target.label,
          context: target.context,
        });
      });
      const firstSep = ctxMenuEl.querySelector('.mi-sep');
      if (firstSep) ctxMenuEl.insertBefore(btn, firstSep);
      else ctxMenuEl.appendChild(btn);
      // Keep menu within viewport bottom
      const rect = ctxMenuEl.getBoundingClientRect();
      if (rect.bottom > window.innerHeight - 8) {
        ctxMenuEl.style.top = `${Math.max(8, window.innerHeight - rect.height - 8)}px`;
      }
    };
    const obs = new MutationObserver(() => injectCtxItem());
    obs.observe(ctxMenuEl, { childList: true, attributes: true, attributeFilter: ['hidden'] });
  }

  // ---------- URL Deep-Link Restore (SC ready + hashchange) ----------
  function applyHashDeepLink(fromHashChange) {
    const loc = getLocation();
    if (!loc) return;
    const parsed = readDeepLinkFromHash(loc.hash || '');
    if (!parsed.code) {
      if (fromHashChange && state.open) {
        close(false, { skipHashSync: true });
      }
      return;
    }
    if (state.open && state.path === parsed.code) {
      if (parsed.line && (parsed.line !== state.hlStart || (parsed.endLine || parsed.line) !== state.hlEnd)) {
        jumpToLine(parsed.line, parsed.endLine || parsed.line);
      }
      return;
    }
    open(parsed.code, {
      line: parsed.line || 0,
      endLine: parsed.endLine || parsed.line || 0,
    }, { fromHash: Boolean(fromHashChange) });
  }

  function syncFromHash(fromHashChange = false) {
    applyHashDeepLink(Boolean(fromHashChange));
  }

  function scheduleInitialHashSync() {
    const loc = getLocation();
    if (!loc || !readDeepLinkFromHash(loc.hash || '').code) return;
    const run = () => {
      if (!state.open) applyHashDeepLink(false);
    };
    if (typeof queueMicrotask === 'function') queueMicrotask(run);
    else if (typeof Promise === 'function') Promise.resolve().then(run);
    else setTimeout(run, 0);
  }

  if (typeof SC.on === 'function') {
    SC.on('ready', () => applyHashDeepLink(false));
  }
  window.addEventListener('hashchange', () => applyHashDeepLink(true));
  window.addEventListener('popstate', () => applyHashDeepLink(true));

  // ---------- Public Global API ----------
  window.ZL_OPEN_CODE = (path, opts) => open(path, opts || {});
  window.ZL_OPEN_CONTRACT = (spec) => openContract(spec || {});
  window.ZL_CODE_VIEWER = Object.freeze({
    open: (path, opts) => open(path, opts || {}),
    openContract: (spec) => openContract(spec || {}),
    close,
    isOpen,
    getState: getPublicState,
    getMeta: getPublicMeta,
    setFlowHighlights,
    handleKeydown,
    clearCache,
    highlightText,
    highlightSyncTarget,
    syncOverlayLayer,
    getDeepLink,
    syncFromHash,
    openSplit: (path, opts) => openSplit(path, opts || {}),
    closeSplit,
    _internal: Object.freeze({
      normalizePath,
      detectLang,
      detectFixedCobolFile,
      isLikelyFixedCobol,
      maskCommentsForXref,
      highlightLine,
      applyFindMarks,
      locateQueryInLines,
      locateAssignLine,
      findCrossRefSpans,
      findEmbeddedExcerpt,
      buildLineAnnotations,
      buildFileRelations,
      buildEgoNeighborhood,
      resolveClientContract,
      parseLineSyncTarget,
      findSyncMatchedLines,
      toggleNeighborhood,
      jumpToTrailHop,
      scoreFileMatch,
      resolveEditorHref,
      enhancePanel,
      enhanceAskSheet,
      detectIncludeOnLine,
      detectCobolBoundary,
      extractFallbackJclDds,
      extractFallbackCobolAssigns,
      buildDeepLinkHash,
      readDeepLinkFromHash,
      normalizeGitDiff,
      buildSplitSuggestions,
      buildParagraphLensMap,
      buildJclDdBindingMap,
      buildCobolAssignBindingMap,
      findJclBindingsForCobolDd,
      setFontSize,
      getLineHeightPx,
      togglePeek,
      swapSplitWithPrimary,
      getState: () => ({
        ...state,
        egoOpen: isEgoVisible(),
        trail: state.trail.map((x) => ({ ...x })),
        contract: { ...state.contract },
        split: { ...state.split },
        peeksCount: state.peeks.size,
      }),
    }),
  });
  scheduleInitialHashSync();
})();
