// lucille: Universal Mainframe & Source Intelligence UI (ui/99c-cobol-intel.js).
// Implements interactive multi-language source inspection for the code viewer:
//   1. Universal Multi-Language Hover Cards (COBOL, JCL/PROC, PL/I, HLASM, SQL/DDL,
//      BMS/MFS, IMS DBD/PSB, CICS CSD, REXX, and Workspace Graph Entities) across
//      primary pane, split pane, and inline COPY/INCLUDE peek cards.
//   2. Intra-Program Paragraph Call Tree Modal (PERFORM / THRU / GO TO / recursion detection)
//   3. Field-Level Data Flow Drawer/Modal (writes/reads/checks/passes, peer chaining, boundaries, code highlights)
//   4. Cross-Program Field Change Impact Modal (#zl-field-impact-modal)
// Exposes window.ZL_COBOL_INTEL, window.ZL_SOURCE_INTEL, window.ZL_OPEN_PARA_TREE,
// window.ZL_OPEN_DATAFLOW, and window.ZL_OPEN_FIELD_IMPACT.
(() => {
  'use strict';

  const SC = typeof window !== 'undefined' ? window.Floorplan : null;

  const MAX_SYMBOL_CACHE = 60;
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
    'END-DIVIDE', 'END-EVALUATE', 'END-IF', 'END-MULTIPLY', 'END-OF-PAGE',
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
    'ZERO', 'ZEROES', 'ZEROS', 'CICS', 'DLI', 'END-EXEC',
  ]);

  const GENERIC_GRAPH_STOPWORDS = new Set([
    'AND', 'OR', 'NOT', 'IF', 'THEN', 'ELSE', 'ENDIF', 'END', 'DO', 'FOR', 'TO', 'BY', 'IN', 'OF',
    'ON', 'IS', 'AS', 'AT', 'FROM', 'INTO', 'WITH', 'WHERE', 'WHEN', 'SET', 'CALL', 'COPY', 'EXEC',
    'PROC', 'PROCEDURE', 'DCL', 'DECLARE', 'JOB', 'DD', 'DSN', 'DSNAME', 'DISP', 'PGM', 'SYSOUT',
    'DUMMY', 'PARM', 'SPACE', 'UNIT', 'DCB', 'CREATE', 'ALTER', 'DROP', 'TABLE', 'VIEW', 'INDEX',
    'SELECT', 'INSERT', 'UPDATE', 'DELETE', 'VALUES', 'PRIMARY', 'FOREIGN', 'KEY', 'NULL', 'DEFAULT',
    'CHAR', 'VARCHAR', 'INTEGER', 'INT', 'SMALLINT', 'BIGINT', 'DECIMAL', 'NUMERIC', 'DATE', 'TIME',
    'TIMESTAMP', 'FIXED', 'BIN', 'BINARY', 'DEC', 'FLOAT', 'BIT', 'INIT', 'INITIAL', 'STATIC', 'AUTO',
    'AUTOMATIC', 'BASED', 'EXTERNAL', 'INTERNAL', 'OPTIONS', 'MAIN', 'RETURNS', 'RETURN', 'EXIT',
    'DEFINE', 'GROUP', 'PROGRAM', 'TRANSACTION', 'MAPSET', 'MAP', 'FILE', 'NAME', 'BYTES', 'PARENT',
    'START', 'TYPE', 'LENGTH', 'POS', 'SIZE', 'LINE', 'COLUMN', 'SAY', 'ARG', 'PULL', 'UPPER', 'VAR',
  ]);

  // ---------- Mainframe Reference Dictionaries ----------
  const ZOS_UTILITIES = {
    IDCAMS: {
      title: 'Access Method Services (VSAM & Catalog Utility)',
      summary: 'Creates, alters, copies, lists, and deletes VSAM clusters (KSDS/ESDS/RRDS/LDS), GDG bases, and catalog entries.',
      dds: 'SYSIN (commands: DEFINE CLUSTER, DELETE, REPRO, ALTER, LISTCAT, VERIFY) · SYSPRINT (messages)',
      hint: 'SET MAXCC=0 inside SYSIN often masks nonzero step return codes (e.g. DELETE of absent dataset).',
    },
    SORT: {
      title: 'DFSORT / System Sort-Merge Utility',
      summary: 'High-speed record sorting, merging, filtering (INCLUDE/OMIT), reformatting (INREC/OUTREC/OUTFIL), and ICETOOL processing.',
      dds: 'SORTIN (input) · SORTOUT (output) · SYSIN / DFSPARM (SORT FIELDS=...) · SYSOUT (messages)',
      hint: 'SORT FIELDS=COPY performs fast sequential copy/filter without sorting.',
    },
    DFSORT: {
      title: 'IBM DFSORT Utility',
      summary: 'High-speed z/OS sort, merge, copy, JOINKEYS, and OUTFIL reporting utility.',
      dds: 'SORTIN · SORTOUT · SYSIN · SYSOUT',
      hint: 'Check EQUALS / OPTION VLSHRT when sorting variable-length (VB) records.',
    },
    ICEMAN: {
      title: 'IBM DFSORT (ICEMAN Entry Point)',
      summary: 'Direct alias for IBM DFSORT sort/merge/copy utility.',
      dds: 'SORTIN · SORTOUT · SYSIN · SYSOUT',
      hint: '',
    },
    SYNCSORT: {
      title: 'SyncSort z/OS Sort-Merge Utility',
      summary: 'High-speed sort, merge, copy, and record transformation utility.',
      dds: 'SORTIN · SORTOUT · SYSIN · SYSOUT',
      hint: '',
    },
    IEBGENER: {
      title: 'Sequential Dataset Copy & Reformat Utility',
      summary: 'Copies sequential datasets or PDS members from SYSUT1 to SYSUT2, optionally reformatting fields via SYSIN control cards.',
      dds: 'SYSUT1 (source) · SYSUT2 (target) · SYSIN (DUMMY for straight copy) · SYSPRINT',
      hint: 'With SYSIN DD DUMMY, many shops route IEBGENER through ICEGENER for faster copy.',
    },
    IEFBR14: {
      title: 'No-Op Allocation / Disposition Utility',
      summary: 'Clears R15 (RC=0) and branches immediately to R14 so JES/initiator processes DD dataset allocations, cataloging, or deletions.',
      dds: 'Any DD statements whose DISP=(NEW,CATLG) or DISP=(MOD,DELETE) side effects are desired',
      hint: 'DISP=(MOD,DELETE,DELETE) safely deletes a dataset whether or not it currently exists.',
    },
    IKJEFT01: {
      title: 'TSO/E Terminal Monitor Program (Batch TSO & DB2 Launcher)',
      summary: 'Executes TSO commands, REXX/CLIST scripts, and DB2 batch programs (via DSN SYSTEM(...) RUN PROGRAM(...) PLAN(...)).',
      dds: 'SYSTSIN (commands) · SYSTSPRT (TSO output) · SYSEXEC / SYSPROC (REXX/CLIST libs)',
      hint: 'IKJEFT01 often returns RC=0 even after command errors; IKJEFT1A/IKJEFT1B propagate nonzero command/abend return codes.',
    },
    IKJEFT1A: {
      title: 'TSO/E Batch Monitor (Propagates Command Return Codes)',
      summary: 'Like IKJEFT01, runs batch TSO/REXX/DB2 commands via SYSTSIN but propagates nonzero command/abend return codes to the JCL step.',
      dds: 'SYSTSIN · SYSTSPRT · SYSEXEC',
      hint: '',
    },
    IKJEFT1B: {
      title: 'TSO/E Batch Monitor (Strict Return Code Propagation)',
      summary: 'Batch TSO/REXX/DB2 launcher that halts on unauthorized/failed commands and propagates return codes to the JCL step.',
      dds: 'SYSTSIN · SYSTSPRT · SYSEXEC',
      hint: '',
    },
    DFHCSDUP: {
      title: 'CICS System Definition (CSD) Offline Utility',
      summary: 'Batch utility that defines, alters, copies, lists, and deletes CICS resource definitions (TRANSACTION, PROGRAM, FILE, MAPSET) in DFHCSD.',
      dds: 'DFHCSD (CSD VSAM file) · SYSIN (DEFINE/ALTER/LIST cards) · SYSPRINT',
      hint: 'Changes in DFHCSD take effect in CICS after CEDA INSTALL or cold/initial start.',
    },
    DFSRRC00: {
      title: 'IMS Region Controller',
      summary: 'Launches IMS batch (DLI/DBB) and BMP application programs with a specified application program and PSB.',
      dds: 'IMS / IMSACB · STEPLIB · DFSRESLB · IEFRDER (IMS log) · database DDs',
      hint: "PARM=('DLI,pgm,psb') runs offline DLI; PARM=('BMP,pgm,psb,in,out') connects to an online IMS control region.",
    },
    IEBCOPY: {
      title: 'PDS / PDSE Library Copy & Compress Utility',
      summary: 'Copies, merges, unloads, loads, or compresses Partitioned Datasets (PDS/PDSE) with SELECT/EXCLUDE member filters.',
      dds: 'SYSUT1 / INDD · SYSUT2 / OUTDD · SYSIN · SYSPRINT',
      hint: '',
    },
    DSNUTILB: {
      title: 'DB2 Online Utilities Driver',
      summary: 'Executes DB2 utilities such as LOAD, UNLOAD, REORG, RUNSTATS, COPY, RECOVER, and CHECK DATA.',
      dds: 'SYSIN (utility statements) · SYSPRINT · SYSREC · SYSPUNCH',
      hint: 'Uses UTPROC/UID in PARM for restartable DB2 utility phases.',
    },
    DSNTEP2: {
      title: 'DB2 Batch Dynamic SQL Processor',
      summary: 'Reads arbitrary SQL DDL/DML statements from SYSIN and formats query results to SYSPRINT.',
      dds: 'SYSIN (SQL) · SYSPRINT (results) · SYSTSIN (DSN RUN PROGRAM(DSNTEP2))',
      hint: '',
    },
    DSNTIAD: {
      title: 'DB2 Batch Dynamic SQL Runner (Non-SELECT DDL/DML)',
      summary: 'Executes dynamic non-SELECT SQL (DDL, GRANT, INSERT/UPDATE/DELETE) from SYSIN under TSO DSN.',
      dds: 'SYSIN · SYSPRINT · SYSTSIN',
      hint: '',
    },
    IRXJCL: {
      title: 'Batch REXX Interpreter',
      summary: 'Runs a REXX exec directly in MVS batch without starting TSO TMP (PARM="execname args").',
      dds: 'SYSEXEC (REXX library) · SYSTSIN · SYSTSPRT',
      hint: 'ADDRESS TSO commands are unavailable under IRXJCL; use IKJEFT01 when TSO services are required.',
    },
    BPXBATCH: {
      title: 'z/OS UNIX System Services Batch Launcher',
      summary: 'Runs z/OS UNIX shell scripts (PARM="SH ...") or executable programs (PARM="PGM ...") in batch.',
      dds: 'STDIN · STDOUT · STDERR · STDENV',
      hint: '',
    },
  };

  const HLASM_REGISTERS = {
    R0: { num: 0, role: 'Work / system parameter register', detail: 'Volatile across calls and SVCs; cannot be used as a base or index register (0 means no register).' },
    R1: { num: 1, role: 'Parameter list pointer (PLIST)', detail: 'Points to fullword address list on CALL (high-order bit X\'80\' marks last parameter); volatile across macros/SVCs.' },
    R2: { num: 2, role: 'General work / base register', detail: 'Callee must save and restore (STM 14,12,12(13)); modified by TRT instruction.' },
    R3: { num: 3, role: 'General work / base register', detail: 'Callee must save and restore across external calls.' },
    R4: { num: 4, role: 'General work / base register', detail: 'Callee must save and restore across external calls.' },
    R5: { num: 5, role: 'General work / base register', detail: 'Callee must save and restore across external calls.' },
    R6: { num: 6, role: 'General work / base register', detail: 'Callee must save and restore across external calls.' },
    R7: { num: 7, role: 'General work / base register', detail: 'Callee must save and restore across external calls.' },
    R8: { num: 8, role: 'General work / base register', detail: 'Callee must save and restore across external calls.' },
    R9: { num: 9, role: 'General work / base register', detail: 'Callee must save and restore across external calls.' },
    R10: { num: 10, role: 'General work / base register', detail: 'Callee must save and restore across external calls.' },
    R11: { num: 11, role: 'General work / secondary base register', detail: 'Often used as secondary code base or DSECT base (e.g. EIB/COMMAREA in CICS).' },
    R12: { num: 12, role: 'Conventional program base register', detail: 'Commonly established via LARL/LR R12,R15 + USING CSECT,R12 (or LE CAA pointer).' },
    R13: { num: 13, role: 'Register Save Area pointer (72-byte 18F)', detail: 'Must always address a valid 72-byte (18-fullword) OS save area chained at +4 (backward) and +8 (forward).' },
    R14: { num: 14, role: 'Return address register', detail: 'Set by BALR/BASR R14,R15 on call; BR R14 returns control to caller; volatile across macros/SVCs.' },
    R15: { num: 15, role: 'Entry point address & return code', detail: 'Holds callee entry address on CALL/BALR/BASR and return code on exit (0 = normal completion).' },
  };

  const HLASM_MNEMONICS = {
    USING: 'Assembler addressability directive — tells HLASM which base register(s) map a CSECT or DSECT storage layout.',
    DROP: 'Releases base register(s) previously established by USING so HLASM stops generating displacements from them.',
    STM: 'Store Multiple — stores a contiguous range of registers (wrapping R15 → R0) into memory, e.g. STM R14,R12,12(R13) saves caller registers.',
    LM: 'Load Multiple — restores a contiguous range of registers from memory, e.g. LM R14,R12,12(R13).',
    BALR: 'Branch and Link Register — stores next instruction address in R1 (24/31-bit link) and branches to R2 (unless R2 is 0, which just loads current address).',
    BASR: 'Branch and Save Register — mode-clean 31/64-bit call linkage: saves return address in R1 and branches to R2 (R2=0 loads current address without branching).',
    BAL: 'Branch and Link — saves return address in register and branches to storage label.',
    BAS: 'Branch and Save — saves clean return address in register and branches to storage label.',
    MVC: 'Move Character (1–256 bytes, storage-to-storage) — copies bytes left-to-right from operand 2 to operand 1.',
    MVCL: 'Move Character Long — copies arbitrary-length storage blocks (up to 16MB+) with padding/truncation using two even-odd register pairs.',
    MVI: 'Move Immediate — stores a single immediate byte constant into 1 byte of storage.',
    CLC: 'Compare Logical Character (1–256 bytes) — unsigned byte-by-byte comparison setting the Condition Code (equal/low/high).',
    CLI: 'Compare Logical Immediate — compares 1 storage byte against an immediate byte constant and sets the Condition Code.',
    LA: 'Load Address — computes effective storage address (base + index + 12-bit displacement) into a register without accessing memory (clears high bit/byte in 24/31-bit mode).',
    LARL: 'Load Address Relative Long — loads PC-relative storage address (+/- 4GB) into a register without needing a base register.',
    L: 'Load Fullword — loads a 4-byte signed 32-bit integer from storage into a register.',
    LH: 'Load Halfword — loads a 2-byte signed integer from storage and sign-extends to 32 bits.',
    LR: 'Load Register — copies 32-bit value from source register to target register.',
    LTR: 'Load and Test Register — copies register and sets Condition Code for zero, negative, or positive.',
    ST: 'Store Fullword — writes low 4 bytes (32 bits) of a register into storage.',
    STH: 'Store Halfword — writes low 2 bytes (16 bits) of a register into storage.',
    STC: 'Store Character — writes low 1 byte (8 bits) of a register into storage.',
    BCTR: 'Branch on Count Register — decrements R1 by 1 and branches to R2 if R1 != 0 (when R2=0, BCTR Rx,0 simply decrements Rx by 1 with no branch).',
    BCT: 'Branch on Count — decrements register by 1 and branches to label if result is nonzero.',
    BC: 'Branch on Condition — branches to storage address when 4-bit mask matches current Condition Code (mask 15 = unconditional).',
    BCR: 'Branch on Condition Register — branches to address in register when 4-bit mask matches Condition Code (BCR 15,R14 = BR R14; BCR 0,0 = NOPR).',
    BR: 'Unconditional Branch to Register (extended mnemonic for BCR 15,reg) — BR R14 returns to caller.',
    B: 'Unconditional Branch to label (extended mnemonic for BC 15,label).',
    BE: 'Branch if Equal / Zero (CC=0).',
    BNE: 'Branch if Not Equal / Nonzero (CC!=0).',
    BH: 'Branch if High (operand 1 > operand 2).',
    BL: 'Branch if Low (operand 1 < operand 2).',
    BZ: 'Branch if Zero / Ones-complement zero (CC=0).',
    BNZ: 'Branch if Not Zero (CC!=0).',
    SVC: 'Supervisor Call — triggers a z/OS kernel interrupt for an MVS system service (e.g. SVC 35 = WTO, SVC 19 = OPEN, SVC 20 = CLOSE, SVC 13 = ABEND).',
    WTO: 'Write To Operator macro — emits a message to the z/OS system console and JES job log.',
    OPEN: 'z/OS QSAM/BSAM/VSAM macro — opens one or more DCBs/ACBs for INPUT, OUTPUT, or UPDAT.',
    CLOSE: 'z/OS QSAM/BSAM/VSAM macro — flushes buffers and closes open DCBs/ACBs.',
    GET: 'z/OS QSAM macro — reads the next logical record from an open input DCB (move mode or locate mode).',
    PUT: 'z/OS QSAM macro — writes a logical record to an open output DCB.',
    DCB: 'Data Control Block macro — defines z/OS dataset I/O characteristics (DDNAME, DSORG, MACRF, RECFM, LRECL, EODAD).',
    LINK: 'z/OS Supervisor macro — loads and calls an external load module synchronously, returning to the next instruction.',
    XCTL: 'z/OS Supervisor macro — transfers control to another load module without returning to this module.',
    LOAD: 'z/OS Supervisor macro — brings a load module into virtual storage and returns its entry address in R0.',
    SAVE: 'Standard OS linkage macro — saves caller registers into the caller-provided 72-byte R13 save area (SAVE (14,12)).',
    RETURN: 'Standard OS linkage macro — restores caller registers from R13 save area, sets RC in R15, and branches to R14.',
    GETMAIN: 'z/OS virtual storage allocation macro — obtains dynamic working storage.',
    FREEMAIN: 'z/OS virtual storage release macro — frees storage obtained by GETMAIN.',
    STORAGE: 'Modern z/OS virtual storage macro (STORAGE OBTAIN / STORAGE RELEASE).',
    ABEND: 'Terminates the current task abnormally with a user or system completion code and optional dump.',
    ZAP: 'Zero and Add Packed — copies/resizes a packed-decimal (COMP-3) field and sets Condition Code.',
    AP: 'Add Packed — packed-decimal addition in storage.',
    SP: 'Subtract Packed — packed-decimal subtraction in storage.',
    CP: 'Compare Packed — compares two packed-decimal fields in storage and sets Condition Code.',
    PACK: 'Converts zoned-decimal / character digits into packed-decimal format.',
    UNPK: 'Unpacks packed-decimal digits into zoned-decimal printable format.',
    CVB: 'Convert to Binary — converts an 8-byte packed-decimal doubleword into a 32-bit binary register.',
    CVD: 'Convert to Decimal — converts a 32-bit binary register into an 8-byte packed-decimal doubleword.',
    XC: 'Exclusive OR Character — XC X,X idioms clear storage field X to binary zeros.',
    XR: 'Exclusive OR Register — XR R15,R15 clears register R15 to zero.',
    SR: 'Subtract Register — SR R15,R15 clears register R15 to zero.',
  };

  const CICS_COMMANDS = {
    LINK: 'Synchronously invokes another CICS program (creating a new logical level) and returns here on EXEC CICS RETURN.',
    XCTL: 'Transfers control to another CICS program at the same logical level without returning to the caller.',
    RETURN: 'Ends the current CICS program level; at top level with TRANSID(...), sets the next pseudo-conversational transaction.',
    SEND: 'Sends a 3270 BMS map (SEND MAP), text, or control data to the terminal.',
    RECEIVE: 'Reads 3270 user input fields into a BMS map structure (RECEIVE MAP) or terminal buffer.',
    READ: 'Reads a record by key/RBA/RRN from a CICS-managed VSAM file or data table.',
    WRITE: 'Inserts a new record into a CICS-managed file.',
    REWRITE: 'Updates a record previously read with READ UPDATE in a CICS file.',
    DELETE: 'Deletes record(s) from a CICS-managed VSAM file.',
    STARTBR: 'Starts a sequential browse cursor on a CICS file at a specified key.',
    READNEXT: 'Reads the next record forward in an active CICS file browse.',
    READPREV: 'Reads the previous record backward in an active CICS file browse.',
    ENDBR: 'Terminates an active CICS file browse.',
    WRITEQ: 'Writes an item to a CICS Temporary Storage (TS) or Transient Data (TD) queue.',
    READQ: 'Reads an item from a CICS Temporary Storage (TS) or Transient Data (TD) queue.',
    DELETEQ: 'Deletes a CICS Temporary Storage or Transient Data queue.',
    START: 'Schedules an asynchronous CICS transaction to start immediately or after an interval.',
    ASKTIME: 'Retrieves current CICS ABSTIME clock timestamp.',
    FORMATTIME: 'Formats CICS ABSTIME into human-readable date/time fields.',
    HANDLE: 'Registers legacy label/program handlers for CICS conditions, AID keys, or ABENDs.',
    SYNCPOINT: 'Commits (or with ROLLBACK, backs out) all recoverable CICS/DB2/MQ unit-of-work changes.',
    ABEND: 'Terminates the CICS task abnormally with a 4-character ABCODE.',
  };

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

  function detectLanguage(langHint, path) {
    const l = String(langHint || '').trim().toUpperCase();
    const norm = normalizePath(path);
    const dot = norm.lastIndexOf('.');
    const ext = dot >= 0 ? norm.slice(dot + 1).toLowerCase() : '';

    if (l === 'COBOL' || l === 'COPYBOOK') return 'COBOL';
    if (l === 'JCL' || l === 'JOB' || l === 'PROC') return 'JCL';
    if (l === 'PL/I' || l === 'PLI' || l === 'PL1') return 'PL/I';
    if (l === 'HLASM' || l === 'ASM' || l === 'ASSEMBLER') return 'HLASM';
    if (l === 'SQL' || l === 'DDL') return 'SQL';
    if (l === 'BMS') return 'BMS';
    if (l === 'MFS') return 'MFS';
    if (l === 'DBD') return 'DBD';
    if (l === 'PSB' || l === 'IMSGEN') return 'PSB';
    if (l === 'CSD') return 'CSD';
    if (l === 'REXX' || l === 'EXEC') return 'REXX';

    if (['cbl', 'cob', 'cobol', 'cpy', 'copy', 'cut'].includes(ext)) return 'COBOL';
    if (['jcl', 'proc', 'prc', 'cntl'].includes(ext)) return 'JCL';
    if (['pli', 'pl1', 'inc', 'incl', 'plinc'].includes(ext)) return 'PL/I';
    if (['asm', 'hlasm', 'mac', 'mlc', 'maclib', 'alc', 's', 'assemble', 'asmpgm'].includes(ext)) return 'HLASM';
    if (['sql', 'ddl'].includes(ext)) return 'SQL';
    if (ext === 'bms') return 'BMS';
    if (ext === 'mfs') return 'MFS';
    if (ext === 'dbd') return 'DBD';
    if (ext === 'psb') return 'PSB';
    if (ext === 'csd') return 'CSD';
    if (['rexx', 'rex'].includes(ext)) return 'REXX';

    if (l && l !== 'TEXT' && l !== 'UNKNOWN' && l !== 'DEFINITION' && l !== 'DEFS') return l;
    return 'TEXT';
  }

  function sniffLanguageFromLines(lines) {
    const sample = (Array.isArray(lines) ? lines : []).slice(0, 30);
    for (const raw of sample) {
      const s = String(raw || '');
      if (/^\/\/[A-Za-z0-9$@#.*]/.test(s) && /\b(?:JOB|EXEC|DD|PROC|SET)\b/i.test(s)) return 'JCL';
      if (/\b(?:IDENTIFICATION|DATA|PROCEDURE)\s+DIVISION\b/i.test(s) || /^\s*(?:0?[1-9]|[1-4]\d|77|88)\s+[A-Za-z][A-Za-z0-9-]*\s+PIC\b/i.test(s)) return 'COBOL';
      if (/\bDFHMSD\b|\bDFHMDI\b|\bDFHMDF\b/i.test(s)) return 'BMS';
      if (/^\s*DEFINE\s+(?:TRANSACTION|PROGRAM|FILE|MAPSET)\s*\(/i.test(s)) return 'CSD';
      if (/\bDBD\s+NAME=|\bSEGM\s+NAME=/i.test(s)) return 'DBD';
      if (/\bPCB\s+TYPE=|\bSENSEG\s+NAME=|\bPSBGEN\b/i.test(s)) return 'PSB';
      if (/\bCREATE\s+(?:TABLE|VIEW|UNIQUE\s+INDEX|INDEX)\b/i.test(s)) return 'SQL';
      if (/\b(?:CSECT|DSECT|RSECT)\b/.test(s)) return 'HLASM';
      if (/\b(?:DCL|DECLARE)\b[^;]*;|\bPROC\s*\([^)]*\)\s*OPTIONS/i.test(s)) return 'PL/I';
      if (/\bPARSE\s+(?:UPPER\s+)?(?:ARG|VAR|PULL)\b|\bEXECIO\b|\bADDRESS\s+(?:TSO|ISPEXEC|MVS)\b/i.test(s)) return 'REXX';
    }
    return 'COBOL';
  }

  function isCobolLanguage(lang, path) {
    return detectLanguage(lang, path) === 'COBOL';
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

  // ---------- Workspace Graph Index (Cached) ----------
  let graphIdxRef = null;
  let graphIdxSha = '';
  let graphIdx = null;

  function ensureWorkspaceGraphIndex() {
    const G = getGraph();
    const sha = String(getServer()?.graphSha || '');
    if (graphIdx && graphIdxRef === G && graphIdxSha === sha) return graphIdx;
    graphIdxRef = G;
    graphIdxSha = sha;

    const filesByPath = new Map();
    const filesByName = new Map();
    const routesByTran = new Map();
    const datasetsByName = new Map();
    const datasetsByCicsFile = new Map();
    const devresByName = new Map();
    const screensByCode = new Map();
    const callersByPath = new Map();
    const calleesByPath = new Map();
    const includersByPath = new Map();
    const storeUsers = new Map();

    const addMapList = (map, key, val) => {
      if (!key) return;
      if (!map.has(key)) map.set(key, []);
      const arr = map.get(key);
      if (!arr.includes(val)) arr.push(val);
    };

    const ensureStore = (nameUp, kind = 'dataset', nodeId = '') => {
      if (!nameUp) return null;
      if (!storeUsers.has(nameUp)) {
        storeUsers.set(nameUp, { name: nameUp, kind, nodeId, readers: new Set(), writers: new Set() });
      }
      const st = storeUsers.get(nameUp);
      if (nodeId && !st.nodeId) st.nodeId = nodeId;
      if (kind && st.kind === 'dataset' && kind !== 'dataset') st.kind = kind;
      return st;
    };

    for (const f of Array.isArray(G.files) ? G.files : []) {
      if (!f || !f.p) continue;
      const p = normalizePath(f.p);
      filesByPath.set(p, f);
      filesByPath.set(p.toUpperCase(), f);
      const nm = String(f.name || '').trim().toUpperCase();
      const st = stemOf(p);
      if (nm) addMapList(filesByName, nm, f);
      if (st && st !== nm) addMapList(filesByName, st, f);
    }

    const routes = Array.isArray(G.routes) ? G.routes : [];
    for (let i = 0; i < routes.length; i += 1) {
      const r = routes[i];
      if (!r || !r.p) continue;
      const code = String(r.p).trim().toUpperCase();
      if (code && !routesByTran.has(code)) routesByTran.set(code, { route: r, idx: i });
    }

    for (const ds of Array.isArray(G.datasets) ? G.datasets : []) {
      if (!ds || !ds.name) continue;
      const up = String(ds.name).trim().toUpperCase();
      datasetsByName.set(up, ds);
      const st = ensureStore(up, 'dataset');
      for (const r of Array.isArray(ds.readers) ? ds.readers : []) {
        const label = typeof r === 'string' ? r : (r?.name || r?.program || r?.job || r?.path || '');
        if (label) st.readers.add(String(label));
      }
      for (const w of Array.isArray(ds.writers) ? ds.writers : []) {
        const label = typeof w === 'string' ? w : (w?.name || w?.program || w?.job || w?.path || '');
        if (label) st.writers.add(String(label));
      }
      for (const cf of Array.isArray(ds.cics_files) ? ds.cics_files : []) {
        const cfUp = String(cf || '').trim().toUpperCase();
        if (cfUp) datasetsByCicsFile.set(cfUp, ds);
      }
    }

    for (const dr of Array.isArray(G.devres) ? G.devres : []) {
      if (!dr || !dr.name) continue;
      const up = String(dr.name).trim().toUpperCase();
      addMapList(devresByName, up, dr);
      if (up.includes('.')) {
        addMapList(devresByName, up.split('.').pop(), dr);
      }
      const dbName = String(dr.schema?.database || '').trim().toUpperCase();
      if (dbName) addMapList(devresByName, dbName, dr);
      ensureStore(up, dr.kind === 'ims_segment' ? 'ims' : 'table');
    }

    for (const sc of Array.isArray(G.screens) ? G.screens : []) {
      if (!sc) continue;
      const url = String(sc.url || '').trim().toUpperCase();
      const parts = url.split(/\s+/);
      if (parts.length >= 2) addMapList(screensByCode, parts[1], sc);
      else if (parts[0]) addMapList(screensByCode, parts[0], sc);
      for (const bm of Array.isArray(sc.bms_maps) ? sc.bms_maps : []) {
        const mName = String(bm?.map || bm?.name || '').trim().toUpperCase();
        const msName = String(bm?.mapset || '').trim().toUpperCase();
        if (mName) addMapList(screensByCode, mName, sc);
        if (msName) addMapList(screensByCode, msName, sc);
      }
    }

    const nodeLabelById = new Map();
    for (const n of Array.isArray(G.nodes) ? G.nodes : []) {
      if (n && n.id) nodeLabelById.set(String(n.id), String(n.label || n.id));
    }

    for (const lk of Array.isArray(G.links) ? G.links : []) {
      if (!lk || !lk.a || !lk.b) continue;
      const aIsFile = String(lk.a).startsWith('f:');
      const bIsFile = String(lk.b).startsWith('f:');
      const aPath = aIsFile ? normalizePath(lk.a.slice(2)) : '';
      const bPath = bIsFile ? normalizePath(lk.b.slice(2)) : '';
      if (aIsFile && bIsFile && aPath && bPath) {
        if (lk.k === 'call') {
          addMapList(callersByPath, bPath, aPath);
          addMapList(calleesByPath, aPath, bPath);
        } else if (lk.k === 'import') {
          addMapList(includersByPath, bPath, aPath);
        }
      } else if (aIsFile && String(lk.b).startsWith('n:ext.')) {
        const nid = String(lk.b).slice(2);
        const label = (nodeLabelById.get(nid) || '').toUpperCase();
        const names = Array.isArray(lk.names) && lk.names.length ? lk.names : (label ? [label] : []);
        const kind = nid.startsWith('ext.db2') ? 'table' : (nid.startsWith('ext.ims') ? 'ims' : (nid.startsWith('ext.cics') ? 'cics_file' : 'dataset'));
        const fLabel = filesByPath.get(aPath)?.name || baseName(aPath);
        for (const nm of names) {
          const st = ensureStore(String(nm).toUpperCase(), kind, `n:${nid}`);
          if (st && fLabel) st.readers.add(fLabel);
        }
      }
    }

    for (const [rawPath, entry] of Object.entries(G.code || {})) {
      if (!entry || typeof entry !== 'object') continue;
      const srcPath = normalizePath(rawPath);
      const srcLabel = filesByPath.get(srcPath)?.name || baseName(srcPath);
      for (const c of Array.isArray(entry.calls) ? entry.calls : []) {
        const tgt = normalizePath(Array.isArray(c) ? c[2] : c?.path);
        if (tgt) {
          addMapList(callersByPath, tgt, srcPath);
          addMapList(calleesByPath, srcPath, tgt);
        }
      }
      for (const cp of Array.isArray(entry.copies) ? entry.copies : []) {
        const tgt = normalizePath(Array.isArray(cp) ? cp[2] : cp?.path);
        if (tgt) addMapList(includersByPath, tgt, srcPath);
      }
      for (const d of Array.isArray(entry.data) ? entry.data : []) {
        const dName = String(Array.isArray(d) ? d[0] : (d?.name || '')).trim().toUpperCase();
        const dKind = String(Array.isArray(d) ? d[1] : (d?.kind || 'dataset')).toLowerCase();
        const dAcc = String(Array.isArray(d) ? d[2] : (d?.access || '')).toLowerCase();
        if (!dName) continue;
        const st = ensureStore(dName, dKind.includes('table') ? 'table' : (dKind.includes('ims') ? 'ims' : 'dataset'));
        if (!st || !srcLabel) continue;
        if (dAcc.includes('write') || dAcc.includes('update') || dAcc.includes('insert') || dAcc.includes('delete') || dAcc.includes('out')) {
          st.writers.add(srcLabel);
        } else {
          st.readers.add(srcLabel);
        }
      }
    }

    graphIdx = {
      filesByPath,
      filesByName,
      routesByTran,
      datasetsByName,
      datasetsByCicsFile,
      devresByName,
      screensByCode,
      callersByPath,
      calleesByPath,
      includersByPath,
      storeUsers,
    };
    return graphIdx;
  }

  function findFilePathByName(name, preferredKind = '') {
    const up = String(name || '').trim().toUpperCase();
    if (!up) return '';
    const idx = ensureWorkspaceGraphIndex();
    const byDirectPath = idx.filesByPath.get(normalizePath(name)) || idx.filesByPath.get(up);
    if (byDirectPath) return normalizePath(byDirectPath.p);
    const list = idx.filesByName.get(up);
    if (!list || !list.length) return '';
    if (preferredKind) {
      const hit = list.find((f) => String(f.kind || '').toLowerCase() === preferredKind.toLowerCase());
      if (hit) return normalizePath(hit.p);
    }
    return normalizePath(list[0].p);
  }

  function getRuntimeTierInfo(name, fileEntry = null) {
    const rt = fileEntry?.runtime || getGraph()?.runtime?.byName?.[String(name || '').toUpperCase()] || null;
    if (!rt || typeof rt !== 'object') return null;
    const tier = String(rt.tier || '').toLowerCase();
    if (!tier) return null;
    const execs = Number(rt.executions);
    return {
      tier,
      executions: Number.isFinite(execs) ? execs : null,
      label: Number.isFinite(execs) ? `${tier.toUpperCase()} · ${execs.toLocaleString()} runs` : tier.toUpperCase(),
    };
  }

  function findJclBindingsForDd(ddName, cobolPath = '') {
    const ddUp = String(ddName || '').trim().toUpperCase();
    if (!ddUp) return [];
    const G = getGraph();
    const crud = G.crud || {};
    const members = Array.isArray(crud.members) ? crud.members : [];
    const stores = Array.isArray(crud.stores) ? crud.stores : [];
    const out = [];
    const seen = new Set();
    for (const entry of Array.isArray(crud.disp) ? crud.disp : []) {
      if (!Array.isArray(entry) || entry.length < 3) continue;
      const mem = members[entry[0]];
      const st = stores[entry[1]];
      const uses = Array.isArray(entry[2]) ? entry[2] : [];
      if (!mem || !mem.ref) continue;
      const jclPath = normalizePath(mem.ref);
      if (!jclPath || jclPath === cobolPath) continue;
      const jobName = String(mem.name || stemOf(jclPath));
      const dsn = String(st?.name || '');
      for (const u of uses) {
        if (!Array.isArray(u) || String(u[1] || '').toUpperCase() !== ddUp) continue;
        const step = String(u[0] || '');
        const ln = Math.max(0, Number(u[4]) || 0);
        const key = `${jclPath}|${step}|${dsn}`;
        if (seen.has(key)) continue;
        seen.add(key);
        out.push({ job: jobName, step, dd: ddUp, dsn, path: jclPath, line: ln });
      }
    }
    return out;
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
    graphIdx = null;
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

  // ---------- Domain Decoders (JCL, HLASM, BMS, IMS) ----------
  function decodeJclDisp(rawDisp) {
    let body = String(rawDisp || '').trim().toUpperCase();
    if (body.startsWith('DISP=')) body = body.slice(5).trim();
    const inner = body.startsWith('(') && body.endsWith(')')
      ? body.slice(1, -1)
      : body;
    const parts = inner.split(',').map((x) => x.trim());
    const status = parts[0] || 'NEW';
    const normal = parts[1] || (status === 'NEW' ? 'DELETE' : 'KEEP');
    const abnormal = parts[2] || normal;

    const statusMap = {
      NEW: 'NEW — Allocates a brand-new dataset before the step begins',
      OLD: 'OLD — Existing dataset opened with exclusive ENQ lock (blocks concurrent jobs)',
      SHR: 'SHR — Existing dataset shared concurrently with other readers',
      MOD: 'MOD — Appends to existing dataset, or allocates NEW if absent',
    };
    const dispMap = {
      CATLG: 'CATLG — Retains dataset and records it in the system catalog',
      KEEP: 'KEEP — Retains dataset on volume without updating catalog',
      DELETE: 'DELETE — Scratches and uncatalogs dataset from DASD',
      PASS: 'PASS — Passes dataset via job queue to a subsequent step',
      UNCATLG: 'UNCATLG — Retains dataset on volume but removes catalog entry',
    };

    const risks = [];
    if ((status === 'OLD' || status === 'SHR') && (normal === 'DELETE' || abnormal === 'DELETE')) {
      risks.push(`Destructive disposition: deletes existing dataset on ${normal === 'DELETE' ? 'normal completion' : 'ABEND'}.`);
    }
    if (status === 'MOD') {
      risks.push('Restart risk: re-running a failed MOD step without cleanup can duplicate appended records.');
    }
    if (status === 'OLD' && normal !== 'DELETE') {
      risks.push('Contention note: DISP=OLD holds an exclusive dataset enqueue for the duration of the step.');
    }
    if (status === 'NEW' && !parts[1]) {
      risks.push('Default note: DISP=NEW without a normal disposition defaults to DELETE at step end.');
    }
    if (normal === 'PASS' && abnormal !== 'CATLG' && abnormal !== 'KEEP') {
      risks.push('Passed dataset is not cataloged yet; ensure a downstream step receives or catalogs it.');
    }

    return {
      raw: `DISP=${body}`,
      status,
      normal,
      abnormal,
      statusDesc: statusMap[status] || status,
      normalDesc: dispMap[normal] || normal,
      abnormalDesc: dispMap[abnormal] || abnormal,
      summary: `${status}: ${status === 'NEW' ? 'allocate new' : (status === 'MOD' ? 'append/create' : (status === 'OLD' ? 'exclusive existing' : 'shared existing'))} → on success ${normal}, on ABEND ${abnormal}.`,
      risk: risks.join(' '),
    };
  }

  function decodeJclCond(rawCond) {
    let body = String(rawCond || '').trim().toUpperCase();
    if (body.startsWith('COND=')) body = body.slice(5).trim();
    if (body === 'EVEN') {
      return {
        raw: 'COND=EVEN',
        summary: 'Executes this step EVEN IF a prior step terminated abnormally (ABEND).',
        kvs: [['Behavior', 'Runs regardless of prior step ABENDs']],
      };
    }
    if (body === 'ONLY') {
      return {
        raw: 'COND=ONLY',
        summary: 'Recovery guard — executes this step ONLY IF a prior step ABENDed (skipped on normal runs).',
        kvs: [['Behavior', 'Skipped unless an earlier step ABENDed']],
      };
    }

    const opExplain = {
      GT: { sym: '>', runSym: '>=' },
      GE: { sym: '>=', runSym: '>' },
      EQ: { sym: '==', runSym: '!=' },
      NE: { sym: '!=', runSym: '==' },
      LT: { sym: '<', runSym: '<=' },
      LE: { sym: '<=', runSym: '<' },
    };
    const runExplain = (code, op, step) => {
      const target = step ? `${step}.RC` : 'any prior step RC';
      switch (op) {
        case 'LT': return `Bypassed if ${code} < ${target} (RUNS when ${target} <= ${code})`;
        case 'LE': return `Bypassed if ${code} <= ${target} (RUNS when ${target} < ${code})`;
        case 'GT': return `Bypassed if ${code} > ${target} (RUNS when ${target} >= ${code})`;
        case 'GE': return `Bypassed if ${code} >= ${target} (RUNS when ${target} > ${code})`;
        case 'EQ': return `Bypassed if ${code} == ${target} (RUNS when ${target} != ${code})`;
        case 'NE': return `Bypassed if ${code} != ${target} (RUNS only when ${target} == ${code})`;
        default: return `Bypassed when (${code}, ${op}${step ? ', ' + step : ''}) is true`;
      }
    };

    const tupleRe = /\(?\s*(\d+)\s*,\s*(GT|GE|EQ|NE|LT|LE)(?:\s*,\s*([A-Z0-9$@#_.-]+))?\s*\)?/gi;
    const clauses = [];
    let m;
    while ((m = tupleRe.exec(body)) !== null) {
      if (opExplain[m[2].toUpperCase()]) {
        clauses.push(runExplain(Number(m[1]), m[2].toUpperCase(), m[3] ? m[3].toUpperCase() : ''));
      }
    }
    if (/\bEVEN\b/.test(body)) clauses.push('EVEN: also runs if a prior step ABENDed');
    if (/\bONLY\b/.test(body)) clauses.push('ONLY: runs only if a prior step ABENDed');

    return {
      raw: `COND=${body}`,
      summary: clauses.length
        ? `JCL inverted bypass test — step is skipped if ANY condition tests true: ${clauses.join('; ')}.`
        : `JCL step bypass condition: COND=${body}.`,
      kvs: clauses.map((c, idx) => [`Test ${idx + 1}`, c]),
    };
  }

  function expandJclSymbolics(rawText, symbolicsMap) {
    if (!rawText || !rawText.includes('&')) return rawText;
    return String(rawText).replace(/&([A-Za-z$@#][A-Za-z0-9$@#]*)\.?/g, (full, name) => {
      const up = name.toUpperCase();
      const entry = symbolicsMap && (symbolicsMap[up] || symbolicsMap[`&${up}`]);
      const val = entry ? (typeof entry === 'string' ? entry : entry.resolvedValue) : '';
      if (val !== undefined && val !== '') return val;
      return full;
    });
  }

  function decodeJclDsn(rawDsn, symbolicsMap = null) {
    const clean = String(rawDsn || '').trim().replace(/^['"]|['"]$/g, '');
    const isTemp = clean.startsWith('&&');
    let base = clean;
    let paren = '';
    const pm = /^([^()]+)\(([^)]+)\)$/.exec(clean);
    if (pm) {
      base = pm[1];
      paren = pm[2].trim();
    }
    const isGdg = paren !== '' && /^[+-]?\d+$/.test(paren);
    const member = (!isGdg && paren) ? paren.toUpperCase() : '';
    const gdgNum = isGdg ? parseInt(paren, 10) : null;
    let gdgDesc = '';
    if (isGdg) {
      if (gdgNum > 0) gdgDesc = `Generation (${paren}) — creates +${gdgNum} new GDG generation`;
      else if (gdgNum === 0) gdgDesc = 'Generation (0) — reads current latest GDG generation';
      else gdgDesc = `Generation (${paren}) — reads ${Math.abs(gdgNum)} generation(s) prior to current`;
    }
    const expandedBase = expandJclSymbolics(base, symbolicsMap).toUpperCase();
    return {
      raw: clean,
      base: base.toUpperCase(),
      expandedBase,
      isTemp,
      isGdg,
      gdgGen: isGdg ? paren : '',
      gdgDesc,
      member,
    };
  }

  function decodeHlasmStorageSpec(rawOperand) {
    const op = String(rawOperand || '').trim();
    if (!op) return null;
    // Strip trailing inline comment outside quotes
    let token = '';
    let inQ = false;
    for (let i = 0; i < op.length; i += 1) {
      const ch = op[i];
      if (ch === "'") inQ = !inQ;
      else if (!inQ && (ch === ' ' || ch === '\t')) break;
      token += ch;
    }
    const first = token.split(',')[0] || token;
    const m = /^(\d+)?(FD|AD|[CXBFHDEPLZAVYS])(?:L(\d+(?:\.\d+)?))?(?:'((?:''|[^'])*)'|\(([^)]*)\))?$/i.exec(first);
    if (!m) return null;
    const dup = m[1] !== undefined ? parseInt(m[1], 10) : 1;
    const typeCode = m[2].toUpperCase();
    const explicitLen = m[3] !== undefined ? parseFloat(m[3]) : null;
    const litVal = m[4] !== undefined ? m[4].replace(/''/g, "'") : null;
    const parenVal = m[5] !== undefined ? m[5] : null;

    const typeMeta = {
      C: { sing: 'Character', plur: 'Character fields', def: 1 },
      X: { sing: 'Hexadecimal', plur: 'Hexadecimal fields', def: 1 },
      B: { sing: 'Binary/Bit', plur: 'Bit fields', def: 1 },
      F: { sing: 'Fullword', plur: 'Fullwords', def: 4 },
      FD: { sing: 'Doubleword', plur: 'Doublewords', def: 8 },
      H: { sing: 'Halfword', plur: 'Halfwords', def: 2 },
      D: { sing: 'Doubleword', plur: 'Doublewords', def: 8 },
      E: { sing: 'Short Float', plur: 'Short Floats', def: 4 },
      L: { sing: 'Extended Float', plur: 'Extended Floats', def: 16 },
      P: { sing: 'Packed Decimal', plur: 'Packed Decimals', def: 1 },
      Z: { sing: 'Zoned Decimal', plur: 'Zoned Decimals', def: 1 },
      A: { sing: 'Address', plur: 'Addresses', def: 4 },
      AD: { sing: '64-bit Address', plur: '64-bit Addresses', def: 8 },
      V: { sing: 'External V-con Address', plur: 'External V-con Addresses', def: 4 },
      Y: { sing: 'Halfword Address', plur: 'Halfword Addresses', def: 2 },
      S: { sing: 'Base-Disp S-con', plur: 'Base-Disp S-cons', def: 2 },
    };
    const info = typeMeta[typeCode];
    if (!info) return null;

    let unitBytes = info.def;
    if (explicitLen !== null) {
      unitBytes = Math.ceil(explicitLen);
    } else if (litVal !== null) {
      if (typeCode === 'C' || typeCode === 'Z') unitBytes = Math.max(1, litVal.length);
      else if (typeCode === 'X') unitBytes = Math.max(1, Math.ceil(litVal.length / 2));
      else if (typeCode === 'B') unitBytes = Math.max(1, Math.ceil(litVal.length / 8));
      else if (typeCode === 'P') {
        const digits = litVal.replace(/[^0-9]/g, '').length || 1;
        unitBytes = Math.floor(digits / 2) + 1;
      }
    }

    const totalBytes = dup * unitBytes;
    const byteWord = totalBytes === 1 ? 'byte' : 'bytes';
    let label;
    if (dup === 0) {
      label = `0-dup Group Overlay (${info.sing}) · ${unitBytes}-byte span`;
    } else if (dup > 1 && explicitLen === null && litVal === null) {
      label = `${dup} ${info.plur} · ${totalBytes} ${byteWord}`;
    } else if (dup > 1) {
      label = `${dup} × ${info.sing} (${unitBytes}B) · ${totalBytes} ${byteWord}`;
    } else {
      label = `${info.sing} · ${totalBytes} ${byteWord}`;
    }

    return {
      spec: first,
      dup,
      typeCode,
      typeName: dup > 1 ? info.plur : info.sing,
      unitBytes,
      totalBytes,
      literal: litVal,
      target: parenVal,
      label,
    };
  }

  function decodeBmsAttrb(rawAttrb) {
    let inner = String(rawAttrb || '').trim().toUpperCase();
    if (inner.startsWith('ATTRB=')) inner = inner.slice(6).trim();
    if (inner.startsWith('(') && inner.endsWith(')')) inner = inner.slice(1, -1);
    const flags = inner.split(',').map((f) => f.trim()).filter(Boolean);
    const descMap = {
      ASKIP: 'Auto-skip protected (cursor skips past read-only field)',
      PROT: 'Protected (read-only; user cannot type)',
      UNPROT: 'Unprotected input (user can enter data)',
      NUM: 'Numeric keyboard lock / right-aligned numeric input',
      BRT: 'Bright / high-intensity display',
      NORM: 'Normal intensity display',
      DRK: 'Dark / hidden non-display (passwords or hidden keys)',
      IC: 'Insert Cursor (initial 3270 cursor focus on SEND MAP)',
      FSET: 'MDT pre-set (always transmitted back to CICS on AID key)',
      DET: 'Selector-pen / cursor-select detectable',
    };
    const decoded = flags.map((f) => ({ flag: f, text: descMap[f] || f }));
    return {
      flags,
      decoded,
      summary: decoded.map((d) => `${d.flag}: ${d.text}`).join(' · '),
    };
  }

  function decodeImsProcopt(rawProcopt) {
    let code = String(rawProcopt || '').trim().toUpperCase();
    if (code.startsWith('PROCOPT=')) code = code.slice(8).trim();
    code = code.replace(/^[('"]+|[)'"]+$/g, '');
    if (!code) return null;
    const items = [];
    let rest = code;
    if (rest.includes('LS')) {
      items.push('LS: Load segments in ascending key sequence');
      rest = rest.replace(/LS/g, '');
    }
    const charMap = {
      A: 'A: All operations (Get, Insert, Replace, Delete)',
      G: 'G: Get (read segments)',
      I: 'I: Insert new segments',
      R: 'R: Replace (update segments)',
      D: 'D: Delete segments',
      L: 'L: Initial batch database load',
      O: 'O: Without integrity lock (read-only dirty read, no enqueue)',
      T: 'T: Automatic retry on deadlock with O',
      E: 'E: Exclusive access lock on segment/hierarchy',
      P: 'P: Path calls (D command code) permitted',
      N: 'N: Suppress concurrent update abend',
      K: 'K: Key-only sensitivity (segment data omitted from I/O area)',
    };
    const seen = new Set();
    for (const ch of rest) {
      if (charMap[ch] && !seen.has(ch)) {
        seen.add(ch);
        items.push(charMap[ch]);
      }
    }
    let risk = '';
    if (seen.has('O')) risk = 'Concurrency note: PROCOPT O reads uncommitted data without IRLM/PI integrity locks.';
    else if (seen.has('E')) risk = 'Contention note: PROCOPT E acquires exclusive segment locks blocking concurrent users.';
    return {
      code,
      items,
      summary: items.length ? items.join(' · ') : `IMS Processing Option ${code}`,
      risk,
    };
  }

  // ---------- Client-Side COBOL Symbol Extraction ----------
  function cleanCobolLine(rawLine) {
    let s = String(rawLine ?? '');
    if (!s) return '';
    if (s.length >= 7 && /^[0-9A-Za-z ]{6}[*/]/.test(s)) return '';
    if (/^\s*\*>/.test(s)) return '';
    if (s.length >= 7 && /^[0-9]{6}[ \t]/.test(s)) {
      s = '       ' + s.slice(7);
      if (s.length > 72) s = s.slice(0, 72);
    }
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

  function extractCobolDataItems(list, normPath, baseLine) {
    const symbols = {};
    let section = '';
    const stack = [];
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
    return symbols;
  }

  function augmentCobolExtraSymbols(list, normPath, baseLine, symbols, analysis = null) {
    const fileSelects = new Map();
    let curSelect = null;
    let curFd = null;
    let inProc = false;
    const paras = new Map();
    const paraOrder = [];
    let curPara = null;

    const ensureFileObj = (fname, lineNo) => {
      const up = fname.toUpperCase();
      if (!fileSelects.has(up)) {
        fileSelects.set(up, { name: up, line: lineNo, fdLine: 0, dd: '', assignRaw: '', org: '', access: '', key: '', status: '', records: [] });
      }
      return fileSelects.get(up);
    };

    for (let i = 0; i < list.length; i += 1) {
      const cleaned = cleanCobolLine(list[i]);
      const trimmed = cleaned.trim();
      if (!trimmed) continue;
      const lineNo = baseLine + i;
      const up = trimmed.toUpperCase();

      // COPY / EXEC SQL INCLUDE
      const copyM = /\bCOPY\s+['"]?([A-Z0-9$@#_-]+)['"]?/i.exec(trimmed)
        || /\bEXEC\s+SQL\s+INCLUDE\s+['"]?([A-Z0-9$@#_-]+)['"]?/i.exec(trimmed);
      if (copyM) {
        const member = copyM[1].toUpperCase();
        if (!symbols[member]) {
          const cpyPath = findFilePathByName(member, 'copybook');
          const gIdx = ensureWorkspaceGraphIndex();
          const fEntry = cpyPath ? gIdx.filesByPath.get(cpyPath) : null;
          const incCount = cpyPath ? (gIdx.includersByPath.get(cpyPath) || []).length : 0;
          symbols[member] = {
            name: member,
            kind: 'copybook_ref',
            kindBadge: 'COPYBOOK',
            kindClass: 'is-data',
            language: 'COBOL',
            path: cpyPath || normPath,
            line: cpyPath ? 1 : lineNo,
            signature: trimmed,
            summary: fEntry?.d || `COBOL copybook included at L${lineNo}.`,
            kvs: [
              ...(cpyPath ? [['Path', cpyPath]] : []),
              ...(incCount ? [['Included by', `${incCount} ${incCount === 1 ? 'member' : 'members'}`]] : []),
            ],
            graphLink: cpyPath ? { type: 'impact', target: `f:${cpyPath}`, mapId: `f:${cpyPath}` } : null,
          };
        }
      }

      if (!inProc) {
        if (/\bPROCEDURE\s+DIVISION\b/.test(up)) {
          inProc = true;
          curSelect = null;
          curFd = null;
          continue;
        }
        // SELECT ... ASSIGN TO
        const selM = /\bSELECT\s+(?:OPTIONAL\s+)?([A-Z][A-Z0-9-]*)/i.exec(trimmed);
        if (selM) {
          curSelect = ensureFileObj(selM[1], lineNo);
        }
        if (curSelect) {
          const asgM = /\bASSIGN\s+(?:TO\s+)?['"]?([A-Z0-9$@#_.-]+)['"]?/i.exec(trimmed);
          if (asgM) {
            curSelect.assignRaw = asgM[1].toUpperCase();
            const tail = curSelect.assignRaw.split('.').pop();
            curSelect.dd = tail.replace(/^(?:UT|DA|UR|S)-(?:S-|D-|I-|R-)?/i, '');
          }
          const orgM = /\bORGANIZATION\s+(?:IS\s+)?([A-Z-]+)/i.exec(trimmed);
          if (orgM) curSelect.org = orgM[1].toUpperCase();
          const accM = /\bACCESS\s+(?:MODE\s+)?(?:IS\s+)?([A-Z-]+)/i.exec(trimmed);
          if (accM) curSelect.access = accM[1].toUpperCase();
          const keyM = /\bRECORD\s+KEY\s+(?:IS\s+)?([A-Z0-9-]+)/i.exec(trimmed);
          if (keyM) curSelect.key = keyM[1].toUpperCase();
          const stM = /\b(?:FILE\s+)?STATUS\s+(?:IS\s+)?([A-Z0-9-]+)/i.exec(trimmed);
          if (stM) curSelect.status = stM[1].toUpperCase();
          if (trimmed.endsWith('.')) curSelect = null;
        }

        // FD / SD
        const fdM = /^\s*(?:FD|SD)\s+([A-Z][A-Z0-9-]*)/i.exec(trimmed);
        if (fdM) {
          curFd = ensureFileObj(fdM[1], lineNo);
          curFd.fdLine = lineNo;
          continue;
        }
        if (curFd) {
          if (/^\s*(?:WORKING-STORAGE|LOCAL-STORAGE|LINKAGE)\s+SECTION\b/i.test(trimmed)) {
            curFd = null;
          } else {
            const r01 = /^\s*0?1\s+([A-Z][A-Z0-9-]*)/i.exec(trimmed);
            if (r01 && r01[1].toUpperCase() !== 'FILLER' && !curFd.records.includes(r01[1].toUpperCase())) {
              curFd.records.push(r01[1].toUpperCase());
            }
          }
        }
        continue;
      }

      // Inside PROCEDURE DIVISION: paragraph / section headers
      const secHdr = /^([A-Z0-9][A-Z0-9-]*)\s+SECTION\s*\.\s*$/i.exec(trimmed);
      const paraHdr = !secHdr ? /^([A-Z0-9][A-Z0-9-]*)\s*\.\s*$/i.exec(trimmed) : null;
      const hdrName = (secHdr ? secHdr[1] : (paraHdr ? paraHdr[1] : '')).toUpperCase();
      if (hdrName && !COBOL_KEYWORDS.has(hdrName)) {
        if (curPara) curPara.endLine = lineNo - 1;
        curPara = {
          name: hdrName,
          isSection: Boolean(secHdr),
          line: lineNo,
          endLine: lineNo,
          complexity: 1,
          performs: [],
          performedBy: [],
        };
        if (!paras.has(hdrName)) {
          paras.set(hdrName, curPara);
          paraOrder.push(curPara);
        }
        continue;
      }

      if (curPara) {
        curPara.endLine = lineNo;
        const branches = up.match(/\b(?:IF|WHEN|UNTIL|INVALID|AT\s+END|EXCEPTION|OVERFLOW)\b/g);
        if (branches) curPara.complexity += branches.length;

        const perfRe = /\bPERFORM\s+([A-Z0-9][A-Z0-9-]*)(?:\s+(?:THRU|THROUGH)\s+([A-Z0-9][A-Z0-9-]*))?/g;
        let pm;
        while ((pm = perfRe.exec(up)) !== null) {
          const tgt = pm[1];
          if (COBOL_KEYWORDS.has(tgt) || /^\d+$/.test(tgt)) continue;
          curPara.performs.push({ target: tgt, thru: pm[2] && !COBOL_KEYWORDS.has(pm[2]) ? pm[2] : null, line: lineNo, kind: 'perform' });
        }
        const gotoM = /\bGO\s+(?:TO\s+)?([A-Z0-9][A-Z0-9-]*)/g;
        let gm;
        while ((gm = gotoM.exec(up)) !== null) {
          const tgt = gm[1];
          if (!COBOL_KEYWORDS.has(tgt)) {
            curPara.performs.push({ target: tgt, thru: null, line: lineNo, kind: 'goto' });
          }
        }
      }

      // CALL 'TARGET'
      const callM = /\bCALL\s+['"]([A-Z0-9$@#_-]+)['"]/i.exec(trimmed);
      if (callM) {
        const target = callM[1].toUpperCase();
        if (!symbols[target]) {
          const wsEntity = resolveWorkspaceGraphEntity(target, normPath, 'COBOL');
          if (wsEntity) {
            symbols[target] = wsEntity;
          } else {
            symbols[target] = {
              name: target,
              kind: 'call_target',
              kindBadge: 'CALL TARGET',
              kindClass: 'is-proc',
              language: 'COBOL',
              path: normPath,
              line: lineNo,
              signature: trimmed,
              summary: `External subprogram called via static CALL '${target}' at L${lineNo}.`,
            };
          }
        }
      }
    }

    // Wire paragraph callers from client scan & overlay server analysis.paragraphs if provided
    for (const p of paraOrder) {
      for (const edge of p.performs) {
        const callee = paras.get(edge.target);
        if (callee && !callee.performedBy.some((c) => c.name === p.name)) {
          callee.performedBy.push({ name: p.name, line: edge.line });
        }
      }
    }
    if (Array.isArray(analysis?.paragraphs)) {
      for (const ap of analysis.paragraphs) {
        if (!ap || !ap.name) continue;
        const up = String(ap.name).trim().toUpperCase();
        const existing = paras.get(up) || { name: up, isSection: false, line: Number(ap.line) || 1, endLine: Number(ap.line) || 1, complexity: 1, performs: [], performedBy: [] };
        if (ap.line) existing.line = Number(ap.line);
        if (ap.complexity !== undefined) existing.complexity = Number(ap.complexity) || existing.complexity;
        if (Array.isArray(ap.performs)) existing.performs = ap.performs;
        if (Array.isArray(ap.performedBy)) {
          existing.performedBy = ap.performedBy.map((c) => (typeof c === 'object' && c ? { name: String(c.name || '').toUpperCase(), line: Number(c.line) || 0 } : { name: String(c || '').toUpperCase(), line: 0 }));
        }
        paras.set(up, existing);
      }
    }

    for (const [pName, p] of paras.entries()) {
      if (symbols[pName]) continue;
      const callerCount = p.performedBy.length;
      const calleeNames = [...new Set(p.performs.map((e) => (e.kind === 'goto' ? `${e.target} (GO TO)` : (e.thru ? `${e.target} THRU ${e.thru}` : e.target))))];
      const callerNames = p.performedBy.map((c) => (c.line ? `${c.name} (L${c.line})` : c.name));
      symbols[pName] = {
        name: pName,
        kind: p.isSection ? 'section' : 'paragraph',
        kindBadge: p.isSection ? 'SECTION' : 'PARAGRAPH',
        kindClass: 'is-proc',
        language: 'COBOL',
        sigBadge: `cx ${p.complexity}`,
        path: normPath,
        line: p.line,
        endLine: p.endLine,
        summary: callerCount === 0
          ? `Entry / root ${p.isSection ? 'section' : 'paragraph'} (0 internal callers) · cyclomatic complexity ${p.complexity}.`
          : `Called by ${callerCount} ${callerCount === 1 ? 'paragraph' : 'paragraphs'} · cyclomatic complexity ${p.complexity}.`,
        kvs: [
          ['Callers', callerNames.length ? `${callerCount} · ${callerNames.slice(0, 6).join(', ')}` : '0 (root / fallthrough)'],
          ['Callees', calleeNames.length ? `${calleeNames.length} · ${calleeNames.slice(0, 6).join(', ')}` : 'None (leaf)'],
        ],
        risk: p.complexity > 12 ? `High paragraph complexity (cx ${p.complexity} > 12).` : '',
        openParaTree: true,
      };
    }

    // Register FD / SELECT files with bound JCL DD / dataset info
    if (Array.isArray(analysis?.assigns)) {
      for (const asg of analysis.assigns) {
        if (!asg || !asg.fileName) continue;
        const fObj = ensureFileObj(asg.fileName, Number(asg.line) || 1);
        if (asg.dd) fObj.dd = String(asg.dd).toUpperCase();
      }
    }
    for (const [fName, f] of fileSelects.entries()) {
      if (symbols[fName]) continue;
      const bindings = f.dd ? findJclBindingsForDd(f.dd, normPath) : [];
      const boundDsn = bindings[0]?.dsn || '';
      const boundJclPath = bindings[0]?.path || '';
      const kvs = [];
      if (f.dd) kvs.push(['DD Name', f.dd + (f.assignRaw && f.assignRaw !== f.dd ? ` (ASSIGN ${f.assignRaw})` : '')]);
      if (f.org || f.access) kvs.push(['Mode', [f.org, f.access].filter(Boolean).join(' · ')]);
      if (f.key) kvs.push(['Record Key', f.key]);
      if (f.status) kvs.push(['File Status', f.status]);
      if (f.records.length) kvs.push(['01 Records', f.records.join(', ')]);
      if (bindings.length) {
        kvs.push(['JCL Bindings', bindings.slice(0, 4).map((b) => `${b.job}${b.step ? '.' + b.step : ''}${b.dsn ? ' → ' + b.dsn : ''}`).join(' · ')]);
      }
      symbols[fName] = {
        name: fName,
        kind: 'file',
        kindBadge: 'COBOL FILE (FD)',
        kindClass: 'is-data',
        language: 'COBOL',
        sigBadge: f.dd ? `DD ${f.dd}` : 'SELECT / FD',
        path: normPath,
        line: f.fdLine || f.line,
        splitTargetPath: boundJclPath,
        splitTargetLine: bindings[0]?.line || 1,
        summary: boundDsn
          ? `Logical file ${fName} bound via DD ${f.dd} to dataset ${boundDsn}.`
          : `Logical file ${fName}${f.dd ? ` assigned to JCL DD ${f.dd}` : ''}.`,
        kvs,
        graphLink: boundDsn ? { type: 'lineage', store: boundDsn, storeKind: 'dataset', crudQuery: boundDsn } : null,
      };
    }
  }

  // ---------- Client-Side Non-COBOL Language Extractors ----------
  function extractJclClientSymbols(list, normPath, baseLine) {
    const symbols = {};
    const symbolics = {};
    const lineContext = {};
    let curStep = null;

    const recordSymbolic = (symName, rawVal, lineNo, originKind) => {
      const up = symName.toUpperCase();
      const val = String(rawVal ?? '').trim().replace(/^['"]|['"]$/g, '');
      symbolics[up] = { resolvedValue: val, line: lineNo, originKind };
      const symCard = {
        name: `&${up}`,
        searchQuery: up,
        kind: 'symbolic',
        kindBadge: 'JCL SYMBOLIC',
        kindClass: 'is-asm',
        language: 'JCL',
        sigBadge: `= ${val || "''"}`,
        path: normPath,
        line: lineNo,
        summary: `JCL symbolic parameter &${up} resolved from ${originKind} on L${lineNo}.`,
        kvs: [
          ['Resolved', val || '(empty string)'],
          ['Source', `${originKind} (L${lineNo})`],
        ],
      };
      symbols[`&${up}`] = symCard;
      symbols[up] = symCard;
    };

    // Logical JCL statements (join continuation lines)
    const stmts = [];
    let cur = null;
    for (let i = 0; i < list.length; i += 1) {
      const raw = String(list[i] ?? '');
      const lineNo = baseLine + i;
      if (raw.startsWith('//*') || !raw.startsWith('//')) {
        cur = null;
        continue;
      }
      const trimmed72 = raw.length > 72 ? raw.slice(0, 72) : raw;
      const contM = /^\/\/\s+(\S.*)$/.exec(trimmed72);
      if (cur && contM && !/^(?:JOB|EXEC|DD|PROC|PEND|SET|IF|ELSE|ENDIF|INCLUDE|JCLLIB|OUTPUT)\b/i.test(contM[1])) {
        cur.text += contM[1].trim();
        cur.endLine = lineNo;
        cur.lines.push(lineNo);
        continue;
      }
      const m = /^\/\/([A-Za-z$@#_][A-Za-z0-9$@#_.-]*)?\s+([A-Za-z]+)(?:\s+(.*))?$/.exec(trimmed72);
      if (!m) {
        cur = null;
        continue;
      }
      const op = m[2].toUpperCase();
      const rest = String(m[3] || '').trim();
      let operand = '';
      if (rest) {
        let inQ = false;
        for (let k = 0; k < rest.length; k += 1) {
          const ch = rest[k];
          if (ch === "'") inQ = !inQ;
          else if (!inQ && (ch === ' ' || ch === '\t')) break;
          operand += ch;
        }
      }
      cur = { label: (m[1] || '').toUpperCase(), op, text: operand, line: lineNo, endLine: lineNo, lines: [lineNo] };
      stmts.push(cur);
      if (!operand.endsWith(',')) cur = null;
    }

    // Pass 1: collect PROC defaults & SET symbolics
    for (const st of stmts) {
      if (st.op === 'PROC' || st.op === 'SET') {
        const re = /([A-Za-z$@#][A-Za-z0-9$@#]*)=('(?:''|[^'])*'|[^,\s]*)/g;
        let m;
        while ((m = re.exec(st.text)) !== null) {
          recordSymbolic(m[1], m[2], st.line, st.op === 'PROC' ? 'PROC default' : 'SET statement');
        }
      }
    }

    // Pass 2: build JOB, PROC, EXEC steps, DD cards
    for (const st of stmts) {
      if (st.op === 'JOB' && st.label) {
        symbols[st.label] = {
          name: st.label,
          kind: 'job',
          kindBadge: 'JCL JOB',
          kindClass: 'is-proc',
          language: 'JCL',
          path: normPath,
          line: st.line,
          signature: `//${st.label} JOB ${st.text}`,
          summary: `Batch JCL job header for ${st.label}.`,
        };
      } else if (st.op === 'PROC' && st.label) {
        const defKeys = Object.keys(symbolics);
        symbols[st.label] = {
          name: st.label,
          kind: 'proc',
          kindBadge: 'JCL PROC',
          kindClass: 'is-proc',
          language: 'JCL',
          path: normPath,
          line: st.line,
          signature: `//${st.label} PROC ${st.text}`.trim(),
          summary: `Cataloged/instream JCL procedure ${st.label}.`,
          children: defKeys.map((k) => `&${k}=${symbolics[k].resolvedValue}`),
          childrenLabel: 'Default Symbolics',
        };
      } else if (st.op === 'EXEC') {
        const pgmM = /\bPGM=([A-Za-z0-9$@#_-]+)/i.exec(st.text);
        const procM = /\bPROC=([A-Za-z0-9$@#_-]+)/i.exec(st.text)
          || (!pgmM ? /^([A-Za-z$@#][A-Za-z0-9$@#_-]*)(?=,|$)/i.exec(st.text) : null);
        const pgm = pgmM ? pgmM[1].toUpperCase() : '';
        const proc = procM ? procM[1].toUpperCase() : '';
        const condM = /\bCOND=(\([^)]*(?:\([^)]*\)[^)]*)*\)|[A-Za-z0-9]+)/i.exec(st.text);
        const parmM = /\bPARM=('(?:''|[^'])*'|[^,\s]+)/i.exec(st.text);
        const stepName = st.label || `STEP@L${st.line}`;
        const targetName = pgm || proc;
        const util = pgm ? ZOS_UTILITIES[pgm] : null;
        const targetPath = targetName ? findFilePathByName(targetName, pgm ? 'program' : 'proc') : '';

        curStep = {
          name: stepName,
          pgm,
          proc,
          targetPath,
          cond: condM ? condM[1] : '',
          parm: parmM ? parmM[1] : '',
          line: st.line,
          dds: [],
        };

        const stepCard = {
          name: stepName,
          kind: 'step',
          kindBadge: 'JCL STEP',
          kindClass: 'is-proc',
          language: 'JCL',
          sigBadge: pgm ? `PGM=${pgm}` : (proc ? `PROC=${proc}` : 'EXEC'),
          path: normPath,
          line: st.line,
          splitTargetPath: targetPath,
          summary: util
            ? `Step ${stepName} runs z/OS utility ${pgm}: ${util.title}.`
            : `Step ${stepName} executes ${pgm ? `program ${pgm}` : `procedure ${proc || 'target'}`}.`,
          kvs: [
            ...(pgm ? [['Program', pgm + (targetPath ? ` (${targetPath})` : '')]] : []),
            ...(proc ? [['Procedure', proc + (targetPath ? ` (${targetPath})` : '')]] : []),
            ...(curStep.parm ? [['PARM', curStep.parm]] : []),
            ...(curStep.cond ? [['COND', decodeJclCond(curStep.cond).summary]] : []),
          ],
          children: [],
          childrenLabel: 'Step DDs',
          _stepRef: curStep,
          graphLink: targetPath ? { type: 'impact', target: `f:${targetPath}`, mapId: `f:${targetPath}` } : null,
        };
        if (st.label) symbols[st.label] = stepCard;
        for (const ln of st.lines) lineContext[ln] = { step: curStep, card: stepCard };
      } else if (st.op === 'DD') {
        const ddLabel = st.label || 'CONCAT';
        const dsnM = /\b(?:DSN|DSNAME)=('(?:''|[^'])*'|[^,\s]+)/i.exec(st.text);
        const dispM = /\bDISP=(\([^)]*\)|[A-Za-z]+)/i.exec(st.text);
        const sysoutM = /\bSYSOUT=([^,\s]+)/i.exec(st.text);
        const isDummy = /\bDUMMY\b/i.test(st.text);
        const isInstream = /^\*/.test(st.text) || /\bDATA\b/i.test(st.text);
        const dsnDecoded = dsnM ? decodeJclDsn(dsnM[1], symbolics) : null;
        const dispDecoded = dispM ? decodeJclDisp(dispM[1]) : null;

        if (curStep && st.label) {
          curStep.dds.push(dsnDecoded ? `${st.label} → ${dsnDecoded.expandedBase}` : st.label);
          const stepSym = symbols[curStep.name];
          if (stepSym && stepSym._stepRef === curStep) stepSym.children = curStep.dds.slice();
        }

        const kvs = [];
        if (curStep) kvs.push(['Step', `${curStep.name}${curStep.pgm ? ` (PGM=${curStep.pgm})` : (curStep.proc ? ` (PROC=${curStep.proc})` : '')}`]);
        if (dsnDecoded) {
          kvs.push(['Dataset', dsnDecoded.expandedBase + (dsnDecoded.expandedBase !== dsnDecoded.base ? ` (from ${dsnDecoded.raw})` : '')]);
          if (dsnDecoded.gdgDesc) kvs.push(['GDG', dsnDecoded.gdgDesc]);
          if (dsnDecoded.member) kvs.push(['PDS Member', dsnDecoded.member]);
        } else if (sysoutM) {
          kvs.push(['Allocation', `SYSOUT=${sysoutM[1]} (JES spool output)`]);
        } else if (isDummy) {
          kvs.push(['Allocation', 'DUMMY (null I/O — EOF on read, discard on write)']);
        } else if (isInstream) {
          kvs.push(['Allocation', 'Instream SYSIN control data (DD *)']);
        }
        if (dispDecoded) kvs.push(['DISP', dispDecoded.summary]);

        // Bound COBOL program info
        let boundProgPath = '';
        if (curStep && curStep.pgm && curStep.targetPath) {
          boundProgPath = curStep.targetPath;
          kvs.push(['Bound Program', `${curStep.pgm} (${boundProgPath}) — matches SELECT ... ASSIGN TO ${ddLabel.split('.').pop()}`]);
        }

        const dsName = dsnDecoded && !dsnDecoded.isTemp ? dsnDecoded.expandedBase : '';
        const gIdx = ensureWorkspaceGraphIndex();
        const dsEntry = dsName ? (gIdx.datasetsByName.get(dsName) || null) : null;
        if (dsEntry) {
          const rCnt = (dsEntry.readers || []).length;
          const wCnt = (dsEntry.writers || []).length;
          if (rCnt || wCnt) kvs.push(['Workspace I/O', `${wCnt} writer(s) · ${rCnt} reader(s)`]);
        }

        const ddCard = {
          name: ddLabel,
          kind: 'dd',
          kindBadge: ddLabel.includes('.') ? 'PROC OVERRIDE DD' : 'JCL DD',
          kindClass: 'is-data',
          language: 'JCL',
          sigBadge: dsnDecoded ? dsnDecoded.expandedBase : (sysoutM ? `SYSOUT=${sysoutM[1]}` : (isDummy ? 'DUMMY' : 'DD')),
          path: normPath,
          line: st.line,
          splitTargetPath: boundProgPath,
          summary: dsnDecoded
            ? `Data Definition ${ddLabel} allocating ${dsnDecoded.isTemp ? 'temporary dataset ' : ''}${dsnDecoded.expandedBase}${dsnDecoded.isGdg ? ` (${dsnDecoded.gdgGen})` : ''}.`
            : `JCL Data Definition ${ddLabel}${curStep ? ` in step ${curStep.name}` : ''}.`,
          kvs,
          risk: dispDecoded?.risk || '',
          graphLink: dsName ? { type: 'lineage', store: dsName, storeKind: 'dataset', crudQuery: dsName } : null,
        };

        if (st.label) {
          symbols[st.label] = ddCard;
          if (curStep && !st.label.includes('.')) {
            symbols[`${curStep.name}.${st.label}`] = ddCard;
          }
        }
        for (const ln of st.lines) lineContext[ln] = { dd: ddCard, dsnDecoded, dispDecoded };
      }
    }

    return { symbols, symbolics, lineContext };
  }

  function extractPliClientSymbols(list, normPath, baseLine) {
    const symbols = {};
    const lineContext = {};
    const structStack = [];

    // Strip /* ... */ comments preserving line alignment
    const cleanedLines = list.map((ln) => String(ln ?? '').replace(/\/\*.*?\*\//g, ' '));

    // Scan statements separated by ';'
    let buf = '';
    let bufLine = baseLine;
    const procStack = [];

    const flushPliStmt = (endLineNo) => {
      const stmt = buf.trim();
      const lineNo = bufLine;
      buf = '';
      if (!stmt) return;

      // %INCLUDE member
      const incM = /^%\s*INCLUDE\s+['"]?([A-Za-z0-9_$@#]+)['"]?/i.exec(stmt)
        || /\bEXEC\s+SQL\s+INCLUDE\s+['"]?([A-Za-z0-9_$@#]+)['"]?/i.exec(stmt);
      if (incM) {
        const mem = incM[1].toUpperCase();
        const incPath = findFilePathByName(mem, 'copybook');
        symbols[mem] = {
          name: mem,
          kind: 'include',
          kindBadge: 'PL/I %INCLUDE',
          kindClass: 'is-data',
          language: 'PL/I',
          path: incPath || normPath,
          line: incPath ? 1 : lineNo,
          signature: `${stmt};`,
          summary: incPath ? `PL/I include member resolved to ${incPath}.` : `PL/I %INCLUDE member ${mem} referenced at L${lineNo}.`,
          graphLink: incPath ? { type: 'impact', target: `f:${incPath}`, mapId: `f:${incPath}` } : null,
        };
        return;
      }

      // label: PROC(...) / PROCEDURE(...) / ENTRY(...)
      const procM = /^([A-Za-z_$@#][A-Za-z0-9_$@#]*)\s*:\s*(PROC|PROCEDURE|ENTRY)\b(.*)$/is.exec(stmt);
      if (procM) {
        const pName = procM[1].toUpperCase();
        const kw = procM[2].toUpperCase() === 'ENTRY' ? 'entry' : 'procedure';
        const tail = procM[3].replace(/\s+/g, ' ').trim();
        const paramM = /^\s*\(([^)]*)\)/.exec(tail);
        const params = paramM ? paramM[1].split(',').map((p) => p.trim()).filter(Boolean) : [];
        const optM = /\bOPTIONS\s*\(([^()]*(?:\([^()]*\)[^()]*)*)\)/i.exec(tail);
        const retM = /\bRETURNS\s*\(([^()]*(?:\([^()]*\)[^()]*)*)\)/i.exec(tail);
        const entrySym = {
          name: pName,
          kind: kw,
          kindBadge: kw === 'entry' ? 'PL/I ENTRY' : 'PL/I PROC',
          kindClass: 'is-proc',
          language: 'PL/I',
          sigBadge: params.length ? `(${params.join(', ')})` : '()',
          path: normPath,
          line: lineNo,
          endLine: endLineNo,
          signature: `${pName}: ${procM[2].toUpperCase()}${tail ? ' ' + tail : ''};`,
          summary: `PL/I ${kw}${optM ? ` with OPTIONS(${optM[1].trim()})` : ''}${retM ? ` returning ${retM[1].trim()}` : ''}.`,
          kvs: [
            ['Parameters', params.length ? params.join(', ') : 'None'],
            ...(optM ? [['OPTIONS', optM[1].trim()]] : []),
            ...(retM ? [['RETURNS', retM[1].trim()]] : []),
          ],
        };
        symbols[pName] = entrySym;
        if (kw === 'procedure') procStack.push(entrySym);
        return;
      }

      // END [proc];
      const endM = /^END(?:\s+([A-Za-z_$@#][A-Za-z0-9_$@#]*))?$/i.exec(stmt);
      if (endM && procStack.length) {
        const ended = procStack.pop();
        if (ended) ended.endLine = endLineNo;
        return;
      }

      // DCL / DECLARE
      const dclM = /^(?:DCL|DECLARE)\s+([\s\S]+)$/i.exec(stmt);
      if (dclM) {
        // Split top-level comma items outside parentheses/quotes
        const body = dclM[1];
        const parts = [];
        let curPart = '';
        let depth = 0;
        let inQ = '';
        for (let i = 0; i < body.length; i += 1) {
          const ch = body[i];
          if (inQ) {
            curPart += ch;
            if (ch === inQ) inQ = '';
          } else if (ch === "'" || ch === '"') {
            inQ = ch;
            curPart += ch;
          } else if (ch === '(') {
            depth += 1;
            curPart += ch;
          } else if (ch === ')') {
            depth = Math.max(0, depth - 1);
            curPart += ch;
          } else if (ch === ',' && depth === 0) {
            parts.push(curPart.trim());
            curPart = '';
          } else {
            curPart += ch;
          }
        }
        if (curPart.trim()) parts.push(curPart.trim());

        structStack.length = 0;
        for (const item of parts) {
          const im = /^(?:(\d+)\s+)?(?:\(([^)]+)\)|([A-Za-z_$@#][A-Za-z0-9_$@#]*))(?:\s*\(([^)]*)\))?\s*(.*)$/is.exec(item);
          if (!im) continue;
          const lvl = im[1] ? parseInt(im[1], 10) : 0;
          const names = im[2]
            ? im[2].split(',').map((x) => x.trim().toUpperCase()).filter(Boolean)
            : [im[3].toUpperCase()];
          const dim = im[4] ? `(${im[4].trim()})` : '';
          const attrsRaw = (im[5] || '').replace(/\s+/g, ' ').trim();
          const attrsUp = attrsRaw.toUpperCase();

          if (lvl > 0) {
            while (structStack.length && structStack[structStack.length - 1].lvl >= lvl) {
              structStack.pop();
            }
          } else {
            structStack.length = 0;
          }
          const parentStruct = structStack.length ? structStack[structStack.length - 1] : null;

          const isFile = /\bFILE\b/.test(attrsUp);
          const isEntry = /\bENTRY\b/.test(attrsUp);
          const initM = /\bINIT(?:IAL)?\s*\(([^()]*(?:\([^()]*\)[^()]*)*)\)/i.exec(attrsRaw);
          const initVal = initM ? initM[1].trim() : '';
          const typeAttrs = attrsRaw.replace(/\bINIT(?:IAL)?\s*\((?:[^()]|\([^()]*\))*\)/gi, '').trim();
          const isStruct = lvl > 0 && !typeAttrs;

          for (const nm of names) {
            if (parentStruct && symbols[parentStruct.name]) {
              symbols[parentStruct.name].children = symbols[parentStruct.name].children || [];
              symbols[parentStruct.name].children.push(`${lvl ? lvl + ' ' : ''}${nm}${typeAttrs ? ' ' + typeAttrs : ''}`);
            }
            const bindings = isFile ? findJclBindingsForDd(nm, normPath) : [];
            const boundDsn = bindings[0]?.dsn || '';
            symbols[nm] = {
              name: nm,
              kind: isFile ? 'file' : (isStruct ? 'structure' : (isEntry ? 'entry' : 'variable')),
              kindBadge: isFile ? 'PL/I FILE' : (isStruct ? `PL/I STRUCT (L${lvl})` : (isEntry ? 'PL/I EXT ENTRY' : 'PL/I DCL')),
              kindClass: isEntry ? 'is-proc' : 'is-data',
              language: 'PL/I',
              sigBadge: `${dim ? dim + ' ' : ''}${typeAttrs || (isStruct ? 'STRUCTURE' : 'VARIABLE')}`.trim(),
              path: normPath,
              line: lineNo,
              signature: `DCL ${lvl ? lvl + ' ' : ''}${nm}${dim} ${attrsRaw};`.replace(/\s+/g, ' ').trim(),
              summary: isFile
                ? `PL/I file declaration ${nm}${boundDsn ? ` bound to dataset ${boundDsn}` : ''} (${typeAttrs || 'FILE'}).`
                : `PL/I ${isStruct ? 'structure' : 'data variable'} ${nm}${parentStruct ? ` in ${parentStruct.lvl} ${parentStruct.name}` : ''}.`,
              kvs: [
                ...(lvl ? [['Level', String(lvl)]] : []),
                ...(parentStruct ? [['Parent', `${parentStruct.lvl} ${parentStruct.name}`]] : []),
                ...(typeAttrs ? [['Attributes', typeAttrs]] : []),
                ...(dim ? [['Dimensions', dim]] : []),
                ...(initVal ? [['INIT', initVal]] : []),
                ...(boundDsn ? [['Bound Dataset', boundDsn]] : []),
              ],
              children: [],
              childrenLabel: 'Structure Members',
              graphLink: boundDsn ? { type: 'lineage', store: boundDsn, storeKind: 'dataset', crudQuery: boundDsn } : null,
            };
            if (lvl > 0) {
              structStack.push({ lvl, name: nm });
            }
          }
        }
        return;
      }

      // CALL target(...)
      const callM = /\bCALL\s+([A-Za-z_$@#][A-Za-z0-9_$@#]*)/i.exec(stmt);
      if (callM) {
        const tgt = callM[1].toUpperCase();
        if (!symbols[tgt]) {
          const ws = resolveWorkspaceGraphEntity(tgt, normPath, 'PL/I');
          if (ws) symbols[tgt] = ws;
        }
      }
    };

    for (let i = 0; i < cleanedLines.length; i += 1) {
      const ln = cleanedLines[i];
      if (!ln.trim()) continue;
      let start = 0;
      let inQ = '';
      for (let k = 0; k < ln.length; k += 1) {
        const ch = ln[k];
        if (inQ) {
          if (ch === inQ) inQ = '';
        } else if (ch === "'" || ch === '"') {
          inQ = ch;
        } else if (ch === ';') {
          const piece = ln.slice(start, k);
          if (!buf.trim() && piece.trim()) bufLine = baseLine + i;
          buf += ' ' + piece;
          flushPliStmt(baseLine + i);
          start = k + 1;
        }
      }
      const rem = ln.slice(start);
      if (rem.trim()) {
        if (!buf.trim()) bufLine = baseLine + i;
        buf += ' ' + rem;
      }
    }
    if (buf.trim()) flushPliStmt(baseLine + cleanedLines.length - 1);

    return { symbols, lineContext };
  }

  function extractHlasmClientSymbols(list, normPath, baseLine) {
    const symbols = {};
    const lineContext = {};
    let curSection = '';

    for (let i = 0; i < list.length; i += 1) {
      const raw = String(list[i] ?? '');
      if (!raw.trim() || raw.startsWith('*') || raw.startsWith('.*')) continue;
      const lineNo = baseLine + i;
      const body = raw.length > 71 ? raw.slice(0, 71) : raw;
      const m = /^([A-Za-z$@#_.][A-Za-z0-9$@#_.]*)?(?:\s+([A-Za-z$@#_][A-Za-z0-9$@#_]*)(?:\s+(.*))?)?$/.exec(body);
      if (!m || !m[2]) continue;
      const label = (m[1] || '').toUpperCase();
      const op = m[2].toUpperCase();
      const rest = String(m[3] || '').trim();

      // Split operand vs trailing assembler remark outside quotes
      let operand = '';
      let remark = '';
      if (rest) {
        let inQ = false;
        let splitAt = rest.length;
        for (let k = 0; k < rest.length; k += 1) {
          const ch = rest[k];
          if (ch === "'") inQ = !inQ;
          else if (!inQ && (ch === ' ' || ch === '\t')) {
            splitAt = k;
            break;
          }
        }
        operand = rest.slice(0, splitAt).trim();
        remark = rest.slice(splitAt).trim();
      }

      if (['CSECT', 'DSECT', 'RSECT', 'START'].includes(op)) {
        const secName = label || stemOf(normPath) || op;
        curSection = `${secName} (${op})`;
        const descMap = {
          CSECT: 'Executable Control Section (relocatable code/data unit)',
          DSECT: 'Dummy Control Section (storage overlay template — allocates 0 bytes until mapped with USING)',
          RSECT: 'Read-Only Reentrant Control Section (assembler checks reentrancy)',
          START: 'Initial executable Control Section entry',
        };
        symbols[secName] = {
          name: secName,
          kind: op.toLowerCase(),
          kindBadge: `HLASM ${op}`,
          kindClass: op === 'DSECT' ? 'is-data' : 'is-proc',
          language: 'HLASM',
          path: normPath,
          line: lineNo,
          signature: raw.trim(),
          summary: `${descMap[op] || op}${remark ? ` — ${remark}` : ''}.`,
          children: [],
          childrenLabel: `${op} Fields / Labels`,
        };
        continue;
      }

      if (op === 'MACRO') {
        const nextRaw = String(list[i + 1] ?? '').trim();
        const protoM = /^(?:[A-Za-z$@#&][A-Za-z0-9$@#]*\s+)?([A-Za-z$@#][A-Za-z0-9$@#]*)(?:\s+(.*))?$/.exec(nextRaw);
        if (protoM) {
          const macName = protoM[1].toUpperCase();
          symbols[macName] = {
            name: macName,
            kind: 'macro',
            kindBadge: 'HLASM MACRO',
            kindClass: 'is-proc',
            language: 'HLASM',
            sigBadge: protoM[2] ? protoM[2].split(/\s+/)[0] : '',
            path: normPath,
            line: lineNo,
            signature: nextRaw,
            summary: `Assembler macro definition ${macName}.`,
          };
        }
        continue;
      }

      if ((op === 'DS' || op === 'DC') && (label || operand)) {
        const decoded = decodeHlasmStorageSpec(operand);
        const card = {
          name: label || `${op} ${operand}`,
          kind: 'storage',
          kindBadge: op === 'DS' ? 'HLASM DS' : 'HLASM DC',
          kindClass: 'is-data',
          language: 'HLASM',
          sigBadge: decoded ? decoded.label : operand,
          path: normPath,
          line: lineNo,
          signature: body.trim(),
          summary: decoded
            ? `${op === 'DS' ? 'Storage reservation' : 'Initialized constant'} (${decoded.spec}): ${decoded.label}${remark ? ` — ${remark}` : ''}.`
            : `HLASM ${op} ${operand}${remark ? ` — ${remark}` : ''}.`,
          kvs: [
            ...(decoded ? [['Storage', decoded.label]] : []),
            ...(decoded && decoded.literal !== null ? [['Constant', `'${decoded.literal}'`]] : []),
            ...(curSection ? [['Section', curSection]] : []),
          ],
        };
        if (label) {
          symbols[label] = card;
          const secKey = curSection.split(' ')[0];
          if (secKey && symbols[secKey] && Array.isArray(symbols[secKey].children)) {
            symbols[secKey].children.push(`${label} (${decoded ? decoded.spec : operand})`);
          }
        }
        lineContext[lineNo] = { storageCard: card, decoded };
        continue;
      }

      if (op === 'EQU' && label) {
        const regNumM = /^(\d+)$/.exec(operand);
        const regNum = regNumM ? parseInt(regNumM[1], 10) : -1;
        const regInfo = HLASM_REGISTERS[label] || (regNum >= 0 && regNum <= 15 && /^R\d+$/i.test(label) ? HLASM_REGISTERS[`R${regNum}`] : null);
        symbols[label] = {
          name: label,
          kind: regInfo ? 'register' : 'equ',
          kindBadge: regInfo ? `REGISTER ${regInfo.num}` : 'HLASM EQU',
          kindClass: 'is-asm',
          language: 'HLASM',
          sigBadge: `EQU ${operand}`,
          path: normPath,
          line: lineNo,
          signature: body.trim(),
          summary: regInfo
            ? `Register ${regInfo.num} (${regInfo.role}) — ${regInfo.detail}`
            : `Assembler symbol equate ${label} = ${operand}${remark ? ` (${remark})` : ''}.`,
          kvs: [
            ['Value', operand],
            ...(regInfo ? [['z/OS Linkage', regInfo.role]] : []),
            ...(curSection ? [['Section', curSection]] : []),
          ],
        };
        continue;
      }

      if (op === 'DCB') {
        const dcbName = label || 'DCB';
        const ddM = /\bDDNAME=([A-Za-z0-9$@#]+)/i.exec(operand);
        const dsorgM = /\bDSORG=([A-Za-z0-9]+)/i.exec(operand);
        const macrfM = /\bMACRF=(\([^)]+\)|[A-Za-z]+)/i.exec(operand);
        const recfmM = /\bRECFM=([A-Za-z]+)/i.exec(operand);
        const lreclM = /\bLRECL=(\d+)/i.exec(operand);
        const dd = ddM ? ddM[1].toUpperCase() : label;
        const bindings = dd ? findJclBindingsForDd(dd, normPath) : [];
        const boundDsn = bindings[0]?.dsn || '';
        const card = {
          name: dcbName,
          kind: 'dcb',
          kindBadge: 'HLASM DCB',
          kindClass: 'is-data',
          language: 'HLASM',
          sigBadge: dd ? `DDNAME=${dd}` : 'DCB',
          path: normPath,
          line: lineNo,
          summary: `z/OS Data Control Block${dd ? ` for DD ${dd}` : ''}${boundDsn ? ` → ${boundDsn}` : ''}.`,
          kvs: [
            ...(dd ? [['DDNAME', dd]] : []),
            ...(dsorgM ? [['DSORG', dsorgM[1].toUpperCase()]] : []),
            ...(macrfM ? [['MACRF', macrfM[1].toUpperCase()]] : []),
            ...(recfmM || lreclM ? [['Format', [recfmM ? `RECFM=${recfmM[1]}` : '', lreclM ? `LRECL=${lreclM[1]}` : ''].filter(Boolean).join(' · ')]] : []),
            ...(boundDsn ? [['Bound Dataset', boundDsn]] : []),
          ],
          graphLink: boundDsn ? { type: 'lineage', store: boundDsn, storeKind: 'dataset', crudQuery: boundDsn } : null,
        };
        if (label) symbols[label] = card;
        lineContext[lineNo] = { dcbCard: card };
        continue;
      }

      if (op === 'COPY' && operand) {
        const mem = operand.replace(/^['"]|['"]$/g, '').toUpperCase();
        const cpyPath = findFilePathByName(mem, 'copybook');
        if (mem && !symbols[mem]) {
          symbols[mem] = {
            name: mem,
            kind: 'copybook_ref',
            kindBadge: 'HLASM COPY',
            kindClass: 'is-data',
            language: 'HLASM',
            path: cpyPath || normPath,
            line: cpyPath ? 1 : lineNo,
            signature: body.trim(),
            summary: cpyPath ? `Assembler COPY member resolved to ${cpyPath}.` : `Assembler COPY member ${mem}.`,
            graphLink: cpyPath ? { type: 'impact', target: `f:${cpyPath}`, mapId: `f:${cpyPath}` } : null,
          };
        }
        continue;
      }

      if (['CALL', 'LINK', 'XCTL', 'LOAD'].includes(op) && operand) {
        const epM = /\bEP=([A-Za-z0-9$@#_-]+)/i.exec(operand);
        const directM = !epM ? /^['"]?([A-Za-z$@#][A-Za-z0-9$@#_-]*)['"]?(?=,|$)/.exec(operand) : null;
        const tgt = (epM ? epM[1] : (directM ? directM[1] : '')).toUpperCase();
        if (tgt && !HLASM_REGISTERS[tgt] && !symbols[tgt]) {
          const ws = resolveWorkspaceGraphEntity(tgt, normPath, 'HLASM');
          symbols[tgt] = ws || {
            name: tgt,
            kind: 'call_target',
            kindBadge: `HLASM ${op}`,
            kindClass: 'is-proc',
            language: 'HLASM',
            path: normPath,
            line: lineNo,
            signature: body.trim(),
            summary: `External module invoked via ${op} at L${lineNo}.`,
          };
        }
        continue;
      }

      // Generic labeled instruction (branch target label)
      if (label && !symbols[label]) {
        symbols[label] = {
          name: label,
          kind: 'label',
          kindBadge: 'HLASM LABEL',
          kindClass: 'is-proc',
          language: 'HLASM',
          sigBadge: op,
          path: normPath,
          line: lineNo,
          signature: body.trim(),
          summary: `Assembler instruction label at L${lineNo} (${op} ${operand})${remark ? ` — ${remark}` : ''}.`,
          kvs: curSection ? [['Section', curSection]] : [],
        };
      }
    }

    return { symbols, lineContext };
  }

  function extractSqlClientSymbols(list, normPath, baseLine) {
    const symbols = {};
    const lineContext = {};
    const gIdx = ensureWorkspaceGraphIndex();

    const cleaned = list.map((ln) => String(ln ?? '').replace(/--.*$/, ''));
    let buf = '';
    let bufStart = baseLine;
    const stmts = [];
    for (let i = 0; i < cleaned.length; i += 1) {
      const ln = cleaned[i];
      if (!buf.trim() && ln.trim()) bufStart = baseLine + i;
      buf += (buf ? '\n' : '') + ln;
      if (ln.includes(';')) {
        stmts.push({ text: buf, startLine: bufStart });
        buf = '';
      }
    }
    if (buf.trim()) stmts.push({ text: buf, startLine: bufStart });

    for (const st of stmts) {
      const createTbl = /\bCREATE\s+TABLE\s+(?:([A-Za-z0-9_$@#]+)\.)?([A-Za-z0-9_$@#]+)\s*\(([\s\S]*)\)/i.exec(st.text);
      if (createTbl) {
        const schema = (createTbl[1] || '').toUpperCase();
        const tblName = createTbl[2].toUpperCase();
        const fullName = schema ? `${schema}.${tblName}` : tblName;
        const body = createTbl[3];

        // Parse table-level PRIMARY KEY (...)
        const pkSet = new Set();
        const pkM = /\bPRIMARY\s+KEY\s*\(([^)]+)\)/i.exec(body);
        if (pkM) {
          pkM[1].split(',').forEach((c) => pkSet.add(c.trim().replace(/["']/g, '').toUpperCase()));
        }

        // Split column/constraint clauses outside parens
        const items = [];
        let cur = '';
        let depth = 0;
        let lineOff = 0;
        let itemStartOff = 0;
        for (let i = 0; i < body.length; i += 1) {
          const ch = body[i];
          if (ch === '\n') lineOff += 1;
          if (ch === '(') { depth += 1; cur += ch; }
          else if (ch === ')') { depth = Math.max(0, depth - 1); cur += ch; }
          else if (ch === ',' && depth === 0) {
            items.push({ raw: cur.trim(), relLine: itemStartOff });
            cur = '';
            itemStartOff = lineOff;
          } else {
            if (!cur.trim() && ch !== ' ' && ch !== '\t' && ch !== '\n') itemStartOff = lineOff;
            cur += ch;
          }
        }
        if (cur.trim()) items.push({ raw: cur.trim(), relLine: itemStartOff });

        const headerLinesBeforeBody = st.text.slice(0, createTbl.index + createTbl[0].indexOf('(')).split('\n').length - 1;
        const colNames = [];
        const storeInfo = gIdx.storeUsers.get(fullName) || gIdx.storeUsers.get(tblName) || null;
        const readers = storeInfo ? [...storeInfo.readers] : [];
        const writers = storeInfo ? [...storeInfo.writers] : [];

        for (const it of items) {
          if (/^(?:CONSTRAINT|PRIMARY\s+KEY|FOREIGN\s+KEY|UNIQUE|CHECK)\b/i.test(it.raw)) continue;
          const cm = /^"?([A-Za-z_$@#][A-Za-z0-9_$@#]*)"?\s+([A-Za-z][A-Za-z0-9_]*(?:\s*\([^)]*\))?)(.*)$/is.exec(it.raw);
          if (!cm) continue;
          const colName = cm[1].toUpperCase();
          const sqlType = cm[2].replace(/\s+/g, '').toUpperCase();
          const rest = cm[3].replace(/\s+/g, ' ').trim();
          const notNull = /\bNOT\s+NULL\b/i.test(rest) || /\bPRIMARY\s+KEY\b/i.test(rest);
          if (/\bPRIMARY\s+KEY\b/i.test(rest)) pkSet.add(colName);
          const defM = /\bWITH\s+DEFAULT(?:\s+([^\s,]+|'[^']*'))?|\bDEFAULT\s+([^\s,]+|'[^']*')/i.exec(rest);
          const defVal = defM ? (defM[1] || defM[2] || 'SYSTEM DEFAULT') : '';
          const isPk = pkSet.has(colName);
          const colLine = st.startLine + headerLinesBeforeBody + it.relLine;

          colNames.push(`${colName} ${sqlType}${isPk ? ' PK' : ''}`);
          symbols[colName] = {
            name: colName,
            kind: 'column',
            kindBadge: isPk ? 'SQL PK COLUMN' : 'SQL COLUMN',
            kindClass: 'is-data',
            language: 'SQL',
            sigBadge: `${sqlType}${notNull ? ' NOT NULL' : ''}`,
            path: normPath,
            line: colLine,
            signature: it.raw.replace(/\s+/g, ' '),
            summary: `Column ${colName} (${sqlType}, ${notNull ? 'NOT NULL' : 'NULLABLE'}) on DB2 table ${fullName}.`,
            kvs: [
              ['Table', fullName],
              ['SQL Type', sqlType],
              ['Nullability', notNull ? 'NOT NULL' : 'NULLABLE'],
              ...(isPk ? [['Key', 'PRIMARY KEY']] : []),
              ...(defVal ? [['Default', defVal]] : []),
              ...((readers.length || writers.length) ? [['Table I/O', `${writers.length} writer(s) · ${readers.length} reader(s)`]] : []),
            ],
            graphLink: { type: 'lineage', store: fullName, storeKind: 'table', crudQuery: tblName },
          };
        }

        const tblCard = {
          name: fullName,
          searchQuery: tblName,
          kind: 'table',
          kindBadge: 'DB2 TABLE',
          kindClass: 'is-data',
          language: 'SQL',
          sigBadge: `${colNames.length} cols`,
          path: normPath,
          line: st.startLine,
          summary: `DB2 relational table ${fullName} (${colNames.length} columns${pkSet.size ? `, PK: ${[...pkSet].join(', ')}` : ''}).`,
          kvs: [
            ...(pkSet.size ? [['Primary Key', [...pkSet].join(', ')]] : []),
            ...(writers.length ? [['Writers', `${writers.length} · ${writers.slice(0, 5).join(', ')}`]] : []),
            ...(readers.length ? [['Readers', `${readers.length} · ${readers.slice(0, 5).join(', ')}`]] : []),
          ],
          children: colNames,
          childrenLabel: `Columns (${colNames.length})`,
          graphLink: { type: 'lineage', store: fullName, storeKind: 'table', crudQuery: tblName },
        };
        symbols[tblName] = tblCard;
        symbols[fullName] = tblCard;
        continue;
      }

      const createView = /\bCREATE\s+VIEW\s+(?:([A-Za-z0-9_$@#]+)\.)?([A-Za-z0-9_$@#]+)\b/i.exec(st.text);
      if (createView) {
        const vw = createView[2].toUpperCase();
        const full = createView[1] ? `${createView[1].toUpperCase()}.${vw}` : vw;
        const card = {
          name: full,
          searchQuery: vw,
          kind: 'view',
          kindBadge: 'DB2 VIEW',
          kindClass: 'is-data',
          language: 'SQL',
          path: normPath,
          line: st.startLine,
          signature: st.text.trim().split('\n').slice(0, 3).join(' '),
          summary: `DB2 SQL view ${full}.`,
          graphLink: { type: 'lineage', store: full, storeKind: 'table', crudQuery: vw },
        };
        symbols[vw] = card;
        symbols[full] = card;
        continue;
      }

      const createIdx = /\bCREATE\s+(UNIQUE\s+)?INDEX\s+(?:[A-Za-z0-9_$@#]+\.)?([A-Za-z0-9_$@#]+)\s+ON\s+(?:[A-Za-z0-9_$@#]+\.)?([A-Za-z0-9_$@#]+)\s*\(([^)]+)\)/i.exec(st.text);
      if (createIdx) {
        const isUniq = Boolean(createIdx[1]);
        const idxName = createIdx[2].toUpperCase();
        const onTbl = createIdx[3].toUpperCase();
        const cols = createIdx[4].replace(/\s+/g, ' ').trim();
        symbols[idxName] = {
          name: idxName,
          kind: 'index',
          kindBadge: isUniq ? 'UNIQUE INDEX' : 'DB2 INDEX',
          kindClass: 'is-data',
          language: 'SQL',
          sigBadge: `ON ${onTbl}`,
          path: normPath,
          line: st.startLine,
          summary: `${isUniq ? 'Unique ' : ''}DB2 index ${idxName} on table ${onTbl} (${cols}).`,
          kvs: [
            ['Table', onTbl],
            ['Key Columns', cols],
          ],
          graphLink: { type: 'lineage', store: onTbl, storeKind: 'table', crudQuery: onTbl },
        };
      }
    }

    return { symbols, lineContext };
  }

  function joinAssemblerMacroStatements(list, baseLine) {
    const stmts = [];
    let cur = null;
    for (let i = 0; i < list.length; i += 1) {
      const raw = String(list[i] ?? '');
      const lineNo = baseLine + i;
      if (!raw.trim() || raw.startsWith('*')) {
        cur = null;
        continue;
      }
      const hasCont = raw.length >= 72 && raw[71] !== ' ';
      const slice = raw.length > 71 ? raw.slice(0, 71) : raw;
      if (cur) {
        cur.text += slice.trim();
        cur.lines.push(lineNo);
        if (!hasCont) cur = null;
        continue;
      }
      const m = /^([A-Za-z$@#][A-Za-z0-9$@#]*)?\s+([A-Za-z$@#][A-Za-z0-9$@#]*)(?:\s+(.*))?$/.exec(slice);
      if (!m) continue;
      cur = {
        label: (m[1] || '').toUpperCase(),
        op: m[2].toUpperCase(),
        text: String(m[3] || '').trim(),
        line: lineNo,
        lines: [lineNo],
      };
      stmts.push(cur);
      if (!hasCont) cur = null;
    }
    return stmts;
  }

  function extractBmsMfsClientSymbols(list, normPath, baseLine, lang) {
    const symbols = {};
    const lineContext = {};
    const gIdx = ensureWorkspaceGraphIndex();
    const stmts = joinAssemblerMacroStatements(list, baseLine);
    let curMapset = '';
    let curMap = '';

    for (const st of stmts) {
      if (st.op === 'DFHMSD') {
        if (/TYPE=FINAL/i.test(st.text)) continue;
        const msName = st.label || stemOf(normPath) || 'MAPSET';
        curMapset = msName;
        const langM = /\bLANG=([A-Za-z0-9]+)/i.exec(st.text);
        const modeM = /\bMODE=([A-Za-z0-9]+)/i.exec(st.text);
        const screens = gIdx.screensByCode.get(msName) || [];
        const screenLabels = screens.map((s) => `${s.url || s.id} (${s.name || ''})`.trim());
        const card = {
          name: msName,
          kind: 'mapset',
          kindBadge: 'BMS MAPSET',
          kindClass: 'is-screen',
          language: 'BMS',
          sigBadge: [modeM ? `MODE=${modeM[1]}` : '', langM ? `LANG=${langM[1]}` : ''].filter(Boolean).join(' '),
          path: normPath,
          line: st.line,
          signature: `${msName} DFHMSD ${st.text}`,
          summary: `CICS 3270 BMS Mapset ${msName}${screens.length ? ` backing ${screens.length} online screen(s)` : ''}.`,
          kvs: [
            ...(modeM ? [['MODE', modeM[1].toUpperCase()]] : []),
            ...(langM ? [['LANG', langM[1].toUpperCase()]] : []),
            ...(screenLabels.length ? [['3270 Screens', screenLabels.slice(0, 4).join(' · ')]] : []),
          ],
          children: [],
          childrenLabel: 'Maps',
          graphLink: { type: 'impact', target: `f:${normPath}`, mapId: `f:${normPath}` },
        };
        symbols[msName] = card;
        for (const ln of st.lines) lineContext[ln] = { card };
      } else if (st.op === 'DFHMDI') {
        const mapName = st.label || 'MAP';
        curMap = mapName;
        const sizeM = /\bSIZE=\((\d+)\s*,\s*(\d+)\)/i.exec(st.text);
        const card = {
          name: mapName,
          kind: 'map',
          kindBadge: 'BMS MAP',
          kindClass: 'is-screen',
          language: 'BMS',
          sigBadge: sizeM ? `${sizeM[1]}×${sizeM[2]}` : '3270 MAP',
          path: normPath,
          line: st.line,
          signature: `${mapName} DFHMDI ${st.text}`,
          summary: `3270 screen map ${mapName}${curMapset ? ` in mapset ${curMapset}` : ''}${sizeM ? ` (${sizeM[1]} rows × ${sizeM[2]} cols)` : ''}.`,
          kvs: [
            ...(curMapset ? [['Mapset', curMapset]] : []),
            ...(sizeM ? [['Dimensions', `${sizeM[1]} rows × ${sizeM[2]} columns`]] : []),
          ],
          children: [],
          childrenLabel: 'Named Screen Fields',
        };
        symbols[mapName] = card;
        if (curMapset && symbols[curMapset]) symbols[curMapset].children.push(mapName);
        for (const ln of st.lines) lineContext[ln] = { card };
      } else if (st.op === 'DFHMDF') {
        const posM = /\bPOS=\((\d+)\s*,\s*(\d+)\)/i.exec(st.text);
        const lenM = /\bLENGTH=(\d+)/i.exec(st.text);
        const attrM = /\bATTRB=(\([^)]*\)|[A-Za-z0-9]+)/i.exec(st.text);
        const initM = /\bINITIAL=('(?:''|[^'])*'|"(?:""|[^"])*")/i.exec(st.text);
        const colM = /\bCOLOR=([A-Za-z]+)/i.exec(st.text);
        const picInM = /\bPICIN=('(?:''|[^'])*')/i.exec(st.text);
        const picOutM = /\bPICOUT=('(?:''|[^'])*')/i.exec(st.text);
        const decodedAttr = attrM ? decodeBmsAttrb(attrM[1]) : null;
        const fldName = st.label || (initM ? `LITERAL ${initM[1]}` : `DFHMDF@L${st.line}`);

        const card = {
          name: fldName,
          searchQuery: st.label || curMap || curMapset,
          kind: 'bms_field',
          kindBadge: st.label ? 'BMS FIELD' : 'BMS LITERAL',
          kindClass: 'is-screen',
          language: 'BMS',
          sigBadge: [posM ? `R${posM[1]},C${posM[2]}` : '', lenM ? `LEN=${lenM[1]}` : ''].filter(Boolean).join(' · '),
          path: normPath,
          line: st.line,
          summary: `${st.label ? `3270 field ${st.label}` : 'Constant screen label'}${posM ? ` at row ${posM[1]}, col ${posM[2]}` : ''}${lenM ? ` (${lenM[1]} bytes)` : ''}${curMap ? ` on map ${curMap}` : ''}.`,
          kvs: [
            ...(posM ? [['Position', `Row ${posM[1]}, Column ${posM[2]}`]] : []),
            ...(lenM ? [['Length', `${lenM[1]} bytes`]] : []),
            ...(decodedAttr ? [['ATTRB', decodedAttr.summary]] : []),
            ...(initM ? [['INITIAL', initM[1]]] : []),
            ...(colM ? [['COLOR', colM[1].toUpperCase()]] : []),
            ...(picInM || picOutM ? [['PICTURE', [picInM ? `IN ${picInM[1]}` : '', picOutM ? `OUT ${picOutM[1]}` : ''].filter(Boolean).join(' · ')]] : []),
          ],
        };
        if (st.label) {
          symbols[st.label] = card;
          if (curMap && symbols[curMap]) symbols[curMap].children.push(`${st.label}${posM ? ` (${posM[1]},${posM[2]})` : ''}`);
        }
        for (const ln of st.lines) lineContext[ln] = { card, decodedAttr };
      } else if (['FMT', 'MSG', 'DEV', 'DIV', 'DPAGE', 'LPAGE', 'DFLD', 'MFLD', 'SEG'].includes(st.op)) {
        const mfsDesc = {
          FMT: 'IMS MFS Device Format definition (maps physical 3270 terminal layout)',
          DEV: 'IMS MFS Device characteristics descriptor (TYPE=3270,2 / features)',
          DIV: 'IMS MFS Device Input/Output descriptor (TYPE=INOUT | INPUT | OUTPUT)',
          DPAGE: 'IMS MFS Logical Device Page layout',
          DFLD: 'IMS MFS Device Field (physical screen position, length, and display attributes)',
          MSG: 'IMS MFS Application Message descriptor (maps I/O message segments to a FMT)',
          LPAGE: 'IMS MFS Logical Message Page',
          SEG: 'IMS MFS Message Segment definition',
          MFLD: 'IMS MFS Message Field (maps application program buffer field to DFLD)',
        };
        const posM = /\bPOS=\((\d+)\s*,\s*(\d+)\)/i.exec(st.text);
        const lthM = /\bLTH=(\d+)/i.exec(st.text);
        const typeM = /\bTYPE=([A-Za-z0-9-]+)/i.exec(st.text);
        const sorM = /\bSOR=([A-Za-z0-9$@#]+)/i.exec(st.text);
        const nm = st.label || st.op;
        const card = {
          name: nm,
          kind: `mfs_${st.op.toLowerCase()}`,
          kindBadge: `IMS MFS ${st.op}`,
          kindClass: 'is-screen',
          language: lang || 'MFS',
          sigBadge: [typeM ? `TYPE=${typeM[1]}` : '', posM ? `R${posM[1]},C${posM[2]}` : '', lthM ? `LTH=${lthM[1]}` : ''].filter(Boolean).join(' · '),
          path: normPath,
          line: st.line,
          signature: `${st.label ? st.label + ' ' : ''}${st.op} ${st.text}`.trim(),
          summary: `${mfsDesc[st.op] || st.op}.`,
          kvs: [
            ...(typeM ? [['TYPE', typeM[1].toUpperCase()]] : []),
            ...(sorM ? [['Source FMT', sorM[1].toUpperCase()]] : []),
            ...(posM ? [['Position', `Row ${posM[1]}, Column ${posM[2]}`]] : []),
            ...(lthM ? [['Length', `${lthM[1]} bytes`]] : []),
          ],
        };
        if (st.label) symbols[st.label] = card;
        for (const ln of st.lines) lineContext[ln] = { card };
      }
    }

    return { symbols, lineContext };
  }

  function extractImsDbdPsbClientSymbols(list, normPath, baseLine, lang) {
    const symbols = {};
    const lineContext = {};
    const stmts = joinAssemblerMacroStatements(list, baseLine);
    let curDbd = '';
    let curSegm = '';
    let curPcb = null;

    const imsTypeMap = {
      C: 'Character (C)',
      P: 'Packed Decimal (P)',
      Z: 'Zoned Decimal (Z)',
      F: 'Fullword Binary (F)',
      H: 'Halfword Binary (H)',
      X: 'Hexadecimal (X)',
    };

    for (const st of stmts) {
      if (st.op === 'DBD') {
        const nmM = /\bNAME=([A-Za-z0-9$@#]+)/i.exec(st.text);
        const accM = /\bACCESS=(\([^)]+\)|[A-Za-z0-9]+)/i.exec(st.text);
        const dbName = (nmM ? nmM[1] : (st.label || stemOf(normPath))).toUpperCase();
        curDbd = dbName;
        const card = {
          name: dbName,
          kind: 'dbd',
          kindBadge: 'IMS DBD',
          kindClass: 'is-data',
          language: 'DBD',
          sigBadge: accM ? `ACCESS=${accM[1].toUpperCase()}` : 'DBD',
          path: normPath,
          line: st.line,
          signature: `DBD ${st.text}`,
          summary: `IMS Database Description ${dbName}${accM ? ` (access method ${accM[1].toUpperCase()})` : ''}.`,
          children: [],
          childrenLabel: 'Segments',
          graphLink: { type: 'lineage', store: dbName, storeKind: 'ims', crudQuery: dbName },
        };
        symbols[dbName] = card;
        for (const ln of st.lines) lineContext[ln] = { card };
      } else if (st.op === 'SEGM') {
        const nmM = /\bNAME=([A-Za-z0-9$@#]+)/i.exec(st.text);
        const parM = /\bPARENT=(\([^)]+\)|[A-Za-z0-9$@#]+)/i.exec(st.text);
        const bytM = /\bBYTES=(\(\d+(?:,\d+)?\)|\d+)/i.exec(st.text);
        const segName = (nmM ? nmM[1] : st.label).toUpperCase();
        if (!segName) continue;
        curSegm = segName;
        const parentName = parM ? parM[1].replace(/[()]/g, '').split(',')[0].toUpperCase() : '0 (Root)';
        const bytesVal = bytM ? bytM[1] : '';
        const card = {
          name: segName,
          kind: 'segment',
          kindBadge: parentName.startsWith('0') ? 'IMS ROOT SEGM' : 'IMS SEGM',
          kindClass: 'is-data',
          language: 'DBD',
          sigBadge: bytesVal ? `${bytesVal} bytes` : 'SEGM',
          path: normPath,
          line: st.line,
          signature: `SEGM ${st.text}`,
          summary: `IMS hierarchical segment ${segName}${curDbd ? ` in database ${curDbd}` : ''} (parent: ${parentName}${bytesVal ? `, ${bytesVal} bytes` : ''}).`,
          kvs: [
            ...(curDbd ? [['Database', curDbd]] : []),
            ['Parent', parentName],
            ...(bytesVal ? [['Length', `${bytesVal} bytes`]] : []),
          ],
          children: [],
          childrenLabel: 'Segment Fields',
          graphLink: { type: 'lineage', store: segName, storeKind: 'ims', crudQuery: segName },
        };
        symbols[segName] = card;
        if (curDbd && symbols[curDbd]) symbols[curDbd].children.push(`${segName}${bytesVal ? ` (${bytesVal}B)` : ''}`);
        for (const ln of st.lines) lineContext[ln] = { card };
      } else if (st.op === 'FIELD') {
        const seqM = /\bNAME=\(\s*([A-Za-z0-9$@#]+)\s*,\s*SEQ(?:\s*,\s*([UM]))?\s*\)/i.exec(st.text);
        const plainM = !seqM ? /\bNAME=([A-Za-z0-9$@#]+)/i.exec(st.text) : null;
        const fldName = (seqM ? seqM[1] : (plainM ? plainM[1] : st.label)).toUpperCase();
        if (!fldName) continue;
        const startM = /\bSTART=(\d+)/i.exec(st.text);
        const bytesM = /\bBYTES=(\d+)/i.exec(st.text);
        const typeM = /\bTYPE=([A-Za-z])/i.exec(st.text);
        const tCode = (typeM ? typeM[1] : 'C').toUpperCase();
        const keyDesc = seqM ? (seqM[2] && seqM[2].toUpperCase() === 'M' ? 'Non-unique Sequence Key (SEQ,M)' : 'Unique Sequence Key (SEQ,U)') : '';
        const card = {
          name: fldName,
          kind: 'dbd_field',
          kindBadge: seqM ? 'IMS KEY FIELD' : 'IMS FIELD',
          kindClass: 'is-data',
          language: 'DBD',
          sigBadge: [startM ? `START=${startM[1]}` : '', bytesM ? `${bytesM[1]}B` : '', tCode].filter(Boolean).join(' · '),
          path: normPath,
          line: st.line,
          signature: `FIELD ${st.text}`,
          summary: `IMS field ${fldName}${curSegm ? ` in segment ${curSegm}` : ''}${keyDesc ? ` — ${keyDesc}` : ''}.`,
          kvs: [
            ...(curSegm ? [['Segment', curSegm]] : []),
            ...(startM ? [['Start Pos', `Byte ${startM[1]}`]] : []),
            ...(bytesM ? [['Length', `${bytesM[1]} bytes`]] : []),
            ['Data Type', imsTypeMap[tCode] || tCode],
            ...(keyDesc ? [['Key', keyDesc]] : []),
          ],
          graphLink: curSegm ? { type: 'lineage', store: curSegm, storeKind: 'ims', crudQuery: curSegm } : null,
        };
        symbols[fldName] = card;
        if (curSegm && symbols[curSegm]) {
          symbols[curSegm].children.push(`${fldName}${seqM ? ' [KEY]' : ''}${bytesM ? ` (${bytesM[1]}B)` : ''}`);
        }
        for (const ln of st.lines) lineContext[ln] = { card };
      } else if (st.op === 'PCB') {
        const typeM = /\bTYPE=([A-Za-z0-9]+)/i.exec(st.text);
        const dbdM = /\bDBDNAME=([A-Za-z0-9$@#]+)/i.exec(st.text) || /\bNAME=([A-Za-z0-9$@#]+)/i.exec(st.text);
        const procM = /\bPROCOPT=([A-Za-z]+)/i.exec(st.text);
        const keyLenM = /\bKEYLEN=(\d+)/i.exec(st.text);
        const dbdName = dbdM ? dbdM[1].toUpperCase() : '';
        const pcbName = st.label || (dbdName ? `PCB:${dbdName}` : `PCB@L${st.line}`);
        const decodedProc = procM ? decodeImsProcopt(procM[1]) : null;
        const dbdPath = dbdName ? findFilePathByName(dbdName, 'dbd') : '';

        const card = {
          name: st.label || dbdName || 'PCB',
          searchQuery: dbdName || st.label || 'PCB',
          kind: 'pcb',
          kindBadge: `IMS ${typeM ? typeM[1].toUpperCase() : 'DB'} PCB`,
          kindClass: 'is-data',
          language: lang || 'PSB',
          sigBadge: [dbdName ? `DBD=${dbdName}` : '', decodedProc ? `PROCOPT=${decodedProc.code}` : ''].filter(Boolean).join(' · '),
          path: dbdPath || normPath,
          line: dbdPath ? 1 : st.line,
          localLine: st.line,
          splitTargetPath: dbdPath,
          signature: `${st.label ? st.label + ' ' : ''}PCB ${st.text}`,
          summary: `IMS Program Communication Block${dbdName ? ` targeting database ${dbdName}` : ''}${decodedProc ? ` — ${decodedProc.summary}` : ''}.`,
          kvs: [
            ...(typeM ? [['PCB Type', typeM[1].toUpperCase()]] : []),
            ...(dbdName ? [['DBDNAME', dbdName + (dbdPath ? ` (${dbdPath})` : '')]] : []),
            ...(decodedProc ? [['PROCOPT', decodedProc.summary]] : []),
            ...(keyLenM ? [['KEYLEN', `${keyLenM[1]} bytes`]] : []),
          ],
          risk: decodedProc?.risk || '',
          children: [],
          childrenLabel: 'Sensitive Segments (SENSEG)',
          graphLink: dbdName ? { type: 'lineage', store: dbdName, storeKind: 'ims', crudQuery: dbdName } : null,
        };
        curPcb = card;
        if (st.label) symbols[st.label] = card;
        if (dbdName && !symbols[dbdName]) symbols[dbdName] = card;
        symbols[pcbName] = card;
        for (const ln of st.lines) lineContext[ln] = { card, decodedProc };
      } else if (st.op === 'SENSEG') {
        const nmM = /\bNAME=([A-Za-z0-9$@#]+)/i.exec(st.text);
        const parM = /\bPARENT=([A-Za-z0-9$@#]+)/i.exec(st.text);
        const procM = /\bPROCOPT=([A-Za-z]+)/i.exec(st.text);
        const segName = (nmM ? nmM[1] : st.label).toUpperCase();
        if (!segName) continue;
        const decodedProc = procM ? decodeImsProcopt(procM[1]) : null;
        const card = {
          name: segName,
          kind: 'senseg',
          kindBadge: 'IMS SENSEG',
          kindClass: 'is-data',
          language: lang || 'PSB',
          sigBadge: decodedProc ? `PROCOPT=${decodedProc.code}` : (parM ? `PARENT=${parM[1].toUpperCase()}` : 'SENSEG'),
          path: normPath,
          line: st.line,
          signature: `SENSEG ${st.text}`,
          summary: `PSB sensitive segment view of ${segName}${parM ? ` (parent ${parM[1].toUpperCase()})` : ''}${decodedProc ? ` — ${decodedProc.summary}` : ''}.`,
          kvs: [
            ...(parM ? [['Parent', parM[1].toUpperCase()]] : []),
            ...(decodedProc ? [['PROCOPT', decodedProc.summary]] : []),
          ],
          risk: decodedProc?.risk || '',
          graphLink: { type: 'lineage', store: segName, storeKind: 'ims', crudQuery: segName },
        };
        symbols[segName] = card;
        if (curPcb) curPcb.children.push(`${segName}${decodedProc ? ` (${decodedProc.code})` : ''}`);
        for (const ln of st.lines) lineContext[ln] = { card, decodedProc };
      } else if (st.op === 'PSBGEN') {
        const nmM = /\bPSBNAME=([A-Za-z0-9$@#]+)/i.exec(st.text);
        const langM = /\bLANG=([A-Za-z0-9/]+)/i.exec(st.text);
        const psbName = (nmM ? nmM[1] : stemOf(normPath)).toUpperCase();
        if (psbName) {
          const card = {
            name: psbName,
            kind: 'psb',
            kindBadge: 'IMS PSBGEN',
            kindClass: 'is-proc',
            language: 'PSB',
            sigBadge: langM ? `LANG=${langM[1].toUpperCase()}` : 'PSB',
            path: normPath,
            line: st.line,
            signature: `PSBGEN ${st.text}`,
            summary: `IMS Program Specification Block ${psbName}${langM ? ` for ${langM[1].toUpperCase()}` : ''}.`,
          };
          symbols[psbName] = card;
          for (const ln of st.lines) lineContext[ln] = { card };
        }
      }
    }

    return { symbols, lineContext };
  }

  function extractCsdClientSymbols(list, normPath, baseLine) {
    const symbols = {};
    const lineContext = {};
    const gIdx = ensureWorkspaceGraphIndex();

    // Group DEFINE / ALTER blocks across lines until next DEFINE/ALTER/DELETE/ADD/LIST
    const blocks = [];
    let cur = null;
    for (let i = 0; i < list.length; i += 1) {
      const raw = String(list[i] ?? '');
      const lineNo = baseLine + i;
      if (!raw.trim() || /^\s*\*/.test(raw)) continue;
      const startM = /^\s*(DEFINE|ALTER)\s+([A-Za-z0-9]+)\s*\(\s*([^)]+)\s*\)(.*)$/i.exec(raw);
      if (startM) {
        cur = {
          verb: startM[1].toUpperCase(),
          resType: startM[2].toUpperCase(),
          resName: startM[3].trim().replace(/^['"]|['"]$/g, '').toUpperCase(),
          text: startM[4] || '',
          line: lineNo,
          lines: [lineNo],
        };
        blocks.push(cur);
      } else if (/^\s*(?:DELETE|ADD|REMOVE|LIST|APPEND|COPY)\b/i.test(raw)) {
        cur = null;
      } else if (cur) {
        cur.text += ' ' + raw.trim();
        cur.lines.push(lineNo);
      }
    }

    for (const b of blocks) {
      const kvPairs = [];
      const attrRe = /\b([A-Za-z0-9]+)\s*\(\s*([^)]*)\s*\)/g;
      let m;
      const attrDict = {};
      while ((m = attrRe.exec(b.text)) !== null) {
        const k = m[1].toUpperCase();
        const v = m[2].trim().replace(/^['"]|['"]$/g, '');
        attrDict[k] = v;
        kvPairs.push([k, v]);
      }

      let targetPath = '';
      let graphLink = null;
      if (b.resType === 'TRANSACTION') {
        const pgm = (attrDict.PROGRAM || '').toUpperCase();
        if (pgm) targetPath = findFilePathByName(pgm, 'program');
        const routeHit = gIdx.routesByTran.get(b.resName);
        if (routeHit) graphLink = { type: 'map', mapId: `r:${routeHit.idx}` };
        else if (targetPath) graphLink = { type: 'impact', target: `f:${targetPath}`, mapId: `f:${targetPath}` };
      } else if (b.resType === 'PROGRAM') {
        targetPath = findFilePathByName(b.resName, 'program');
        if (targetPath) graphLink = { type: 'impact', target: `f:${targetPath}`, mapId: `f:${targetPath}` };
      } else if (b.resType === 'MAPSET') {
        targetPath = findFilePathByName(b.resName, 'bms');
        if (targetPath) graphLink = { type: 'impact', target: `f:${targetPath}`, mapId: `f:${targetPath}` };
      } else if (b.resType === 'FILE') {
        const dsn = (attrDict.DSNAME || attrDict.DSN || '').toUpperCase()
          || (gIdx.datasetsByCicsFile.get(b.resName)?.name || '');
        if (dsn) graphLink = { type: 'lineage', store: dsn, storeKind: 'dataset', crudQuery: dsn };
      }

      const card = {
        name: b.resName,
        kind: 'csd_resource',
        kindBadge: `CSD ${b.resType}`,
        kindClass: b.resType === 'TRANSACTION' || b.resType === 'MAPSET' ? 'is-screen' : (b.resType === 'FILE' ? 'is-data' : 'is-proc'),
        language: 'CSD',
        sigBadge: attrDict.GROUP ? `GROUP(${attrDict.GROUP})` : b.verb,
        path: normPath,
        line: b.line,
        splitTargetPath: targetPath,
        signature: `${b.verb} ${b.resType}(${b.resName}) ${b.text.replace(/\s+/g, ' ').trim()}`.trim(),
        summary: `CICS CSD ${b.resType} resource ${b.resName}${attrDict.PROGRAM ? ` → program ${attrDict.PROGRAM}` : ''}${attrDict.DSNAME ? ` → dataset ${attrDict.DSNAME}` : ''}.`,
        kvs: kvPairs.slice(0, 6),
        graphLink,
      };
      symbols[b.resName] = card;
      for (const ln of b.lines) lineContext[ln] = { card };
    }

    return { symbols, lineContext };
  }

  function extractRexxClientSymbols(list, normPath, baseLine) {
    const symbols = {};
    const lineContext = {};
    const routines = new Map();
    const vars = new Map();
    const exposedSet = new Set();

    const recordVar = (rawName, lineNo, sourceDesc) => {
      const clean = rawName.replace(/\.$/, '').toUpperCase();
      if (!clean || GENERIC_GRAPH_STOPWORDS.has(clean) || /^\d/.test(clean)) return;
      const isStem = rawName.endsWith('.') || rawName.includes('.');
      const rootName = clean.split('.')[0];
      if (!vars.has(rootName)) {
        vars.set(rootName, { name: rootName, isStem, firstLine: lineNo, assigns: 0, via: sourceDesc });
      }
      const v = vars.get(rootName);
      if (isStem) v.isStem = true;
      v.assigns += 1;
    };

    let curRoutine = null;
    for (let i = 0; i < list.length; i += 1) {
      const raw = String(list[i] ?? '');
      const stripped = raw.replace(/\/\*.*?\*\//g, ' ').replace(/--.*$/, '').trim();
      if (!stripped) continue;
      const lineNo = baseLine + i;

      // label: [PROCEDURE [EXPOSE ...]]
      const lblM = /^([A-Za-z_@#$][A-Za-z0-9_@#$]*)\s*:\s*(.*)$/i.exec(stripped);
      if (lblM) {
        const rName = lblM[1].toUpperCase();
        const rest = lblM[2].trim();
        const hasProc = /\bPROCEDURE\b/i.test(rest);
        const expM = /\bEXPOSE\s+(.+)$/i.exec(rest);
        const exposed = expM ? expM[1].trim().split(/\s+/).map((x) => x.toUpperCase()) : [];
        exposed.forEach((x) => exposedSet.add(x.replace(/\.$/, '')));
        curRoutine = { name: rName, line: lineNo, hasProc, exposed, args: [], callers: [] };
        routines.set(rName, curRoutine);
        continue;
      }

      // Check PROCEDURE EXPOSE on line immediately after label:
      if (curRoutine && lineNo === curRoutine.line + 1 && /^PROCEDURE\b/i.test(stripped)) {
        curRoutine.hasProc = true;
        const expM = /\bEXPOSE\s+(.+)$/i.exec(stripped);
        if (expM) {
          curRoutine.exposed = expM[1].trim().split(/\s+/).map((x) => x.toUpperCase());
          curRoutine.exposed.forEach((x) => exposedSet.add(x.replace(/\.$/, '')));
        }
        continue;
      }

      // PARSE [UPPER] ARG / VAR / PULL / VALUE ... WITH
      const parseM = /\bPARSE\s+(?:UPPER\s+|LOWER\s+)?(ARG|PULL|VAR|VALUE|SOURCE|VERSION)\b(.*)$/i.exec(stripped);
      if (parseM) {
        const sub = parseM[1].toUpperCase();
        let template = parseM[2].trim();
        if (sub === 'VALUE') {
          const withIdx = template.search(/\bWITH\b/i);
          template = withIdx >= 0 ? template.slice(withIdx + 4).trim() : '';
        } else if (sub === 'VAR') {
          const parts = template.split(/\s+/);
          template = parts.slice(1).join(' ');
        }
        const tVars = (template.replace(/'[^']*'|"[^"]*"/g, ' ').match(/[A-Za-z_][A-Za-z0-9_.]*/g) || []);
        for (const tv of tVars) {
          recordVar(tv, lineNo, `PARSE ${sub}`);
          if (sub === 'ARG' && curRoutine && lineNo <= curRoutine.line + 4) {
            curRoutine.args.push(tv.toUpperCase());
          }
        }
      } else if (/^\s*ARG\s+(.+)$/i.test(stripped) || /^\s*PULL\s+(.+)$/i.test(stripped)) {
        const kw = /^\s*ARG\b/i.test(stripped) ? 'ARG' : 'PULL';
        const rest = stripped.replace(/^\s*(?:ARG|PULL)\s+/i, '');
        const tVars = rest.replace(/'[^']*'|"[^"]*"/g, ' ').match(/[A-Za-z_][A-Za-z0-9_.]*/g) || [];
        tVars.forEach((tv) => recordVar(tv, lineNo, kw));
      }

      // Variable assignment: var = expr (not == or \= or <= or >= and not inside IF ... =)
      if (!/^\s*(?:IF|WHEN|UNTIL|WHILE)\b/i.test(stripped)) {
        const asgM = /^([A-Za-z_][A-Za-z0-9_.]*)\s*=(?!=)\s*(.+)$/.exec(stripped);
        if (asgM) recordVar(asgM[1], lineNo, 'assignment');
      }

      // EXECIO ... (STEM s.)
      const stemM = /\bSTEM\s+([A-Za-z_][A-Za-z0-9_.]*)/i.exec(stripped);
      if (stemM) recordVar(stemM[1].endsWith('.') ? stemM[1] : `${stemM[1]}.`, lineNo, 'EXECIO STEM');

      // CALL routine
      const callM = /\bCALL\s+['"]?([A-Za-z_@#$][A-Za-z0-9_@#$]*)['"]?/i.exec(stripped);
      if (callM) {
        const tgt = callM[1].toUpperCase();
        const r = routines.get(tgt);
        if (r) r.callers.push(`L${lineNo}`);
        else if (!symbols[tgt]) {
          const ws = resolveWorkspaceGraphEntity(tgt, normPath, 'REXX');
          if (ws) symbols[tgt] = ws;
        }
      }
    }

    for (const [rName, r] of routines.entries()) {
      symbols[rName] = {
        name: rName,
        kind: 'routine',
        kindBadge: r.hasProc ? 'REXX PROCEDURE' : 'REXX ROUTINE',
        kindClass: 'is-proc',
        language: 'REXX',
        sigBadge: r.hasProc ? (r.exposed.length ? `EXPOSE ${r.exposed.length}` : 'ISOLATED') : 'SHARED SCOPE',
        path: normPath,
        line: r.line,
        summary: `REXX internal routine ${rName}: ${r.hasProc ? 'local variable scope via PROCEDURE' : 'shares caller variable pool (no PROCEDURE keyword)'}.`,
        kvs: [
          ...(r.args.length ? [['Arguments', r.args.join(', ')]] : []),
          ...(r.exposed.length ? [['EXPOSE', r.exposed.join(' ')]] : []),
          ...(r.callers.length ? [['Called at', r.callers.join(', ')]] : []),
        ],
      };
    }

    for (const [vName, v] of vars.entries()) {
      if (symbols[vName]) continue;
      const isExp = exposedSet.has(vName);
      symbols[vName] = {
        name: v.isStem ? `${vName}.` : vName,
        searchQuery: vName,
        kind: 'variable',
        kindBadge: v.isStem ? 'REXX STEM' : 'REXX VAR',
        kindClass: 'is-data',
        language: 'REXX',
        sigBadge: `${v.assigns} ${v.assigns === 1 ? 'write' : 'writes'}`,
        path: normPath,
        line: v.firstLine,
        summary: `REXX ${v.isStem ? 'compound stem array ' + vName + '.' : 'variable ' + vName} first assigned via ${v.via} on L${v.firstLine}${isExp ? ' (exposed across PROCEDUREs)' : ''}.`,
        kvs: [
          ['First Write', `L${v.firstLine} (${v.via})`],
          ['Assignments', String(v.assigns)],
          ...(isExp ? [['Scope', 'Global via PROCEDURE EXPOSE']] : []),
        ],
      };
    }

    return { symbols, lineContext };
  }

  // ---------- Universal Workspace Graph Entity Fallback ----------
  function resolveWorkspaceGraphEntity(rawToken, activePath = '', lang = '') {
    const clean = String(rawToken || '').trim().replace(/^['":&%]+|['",;.)]+$/g, '');
    if (!clean || clean.length < 2) return null;
    const up = clean.toUpperCase();

    if (lang === 'COBOL' && COBOL_KEYWORDS.has(up)) return null;
    if (GENERIC_GRAPH_STOPWORDS.has(up)) return null;

    const gIdx = ensureWorkspaceGraphIndex();
    const G = getGraph();

    // 1. Dataset match (G.datasets)
    const dsBase = up.replace(/\([+-]?\d+\)$/, '');
    const ds = gIdx.datasetsByName.get(dsBase) || gIdx.datasetsByCicsFile.get(up) || null;
    if (ds) {
      const readers = (ds.readers || []).map((r) => (typeof r === 'string' ? r : (r?.name || r?.program || r?.job || r?.path || ''))).filter(Boolean);
      const writers = (ds.writers || []).map((w) => (typeof w === 'string' ? w : (w?.name || w?.program || w?.job || w?.path || ''))).filter(Boolean);
      const layoutPath = normalizePath(ds.layouts?.[0]?.source?.path || '');
      const layoutLine = Number(ds.layouts?.[0]?.source?.line) || 1;
      const gdgInfo = ds.gdg ? `GDG base${ds.gdg.limit ? ` (LIMIT ${ds.gdg.limit})` : ''}` : '';
      return {
        name: ds.name,
        searchQuery: ds.name,
        kind: 'dataset',
        kindBadge: ds.gdg ? 'GDG DATASET' : 'DATASET',
        kindClass: 'is-data',
        language: 'WORKSPACE',
        sigBadge: `${writers.length}W / ${readers.length}R`,
        path: layoutPath,
        line: layoutPath ? layoutLine : 0,
        splitTargetPath: layoutPath && layoutPath !== normalizePath(activePath) ? layoutPath : '',
        splitTargetLine: layoutLine,
        summary: `Mainframe dataset ${ds.name}${gdgInfo ? ` (${gdgInfo})` : ''}${ds.cics_files?.length ? ` · CICS FILE(${ds.cics_files.join(', ')})` : ''}.`,
        kvs: [
          ...(writers.length ? [['Writers', `${writers.length} · ${writers.slice(0, 5).join(', ')}`]] : []),
          ...(readers.length ? [['Readers', `${readers.length} · ${readers.slice(0, 5).join(', ')}`]] : []),
          ...(layoutPath ? [['Record Layout', `${layoutPath} (L${layoutLine})`]] : []),
        ],
        graphLink: { type: 'lineage', store: ds.name, storeKind: 'dataset', crudQuery: ds.name },
      };
    }

    // 2. DB2 Table / IMS Segment match (G.devres)
    const devList = gIdx.devresByName.get(up);
    if (devList && devList.length) {
      const dr = devList[0];
      const defPath = normalizePath(dr.schema?.source || dr.file || '');
      const isIms = dr.kind === 'ims_segment';
      const stInfo = gIdx.storeUsers.get(String(dr.name).toUpperCase());
      const readers = stInfo ? [...stInfo.readers] : [];
      const writers = stInfo ? [...stInfo.writers] : [];
      const cols = Array.isArray(dr.schema?.columns)
        ? dr.schema.columns.map((c) => `${c.n} ${c.type || ''}${c.pk ? ' PK' : ''}`.trim())
        : (Array.isArray(dr.schema?.fields) ? dr.schema.fields.map((f) => `${f.n} (${f.len || 0}B)`) : []);
      return {
        name: dr.name,
        searchQuery: dr.name,
        kind: isIms ? 'segment' : 'table',
        kindBadge: isIms ? 'IMS SEGMENT' : 'DB2 TABLE',
        kindClass: 'is-data',
        language: isIms ? 'IMS' : 'DB2',
        sigBadge: cols.length ? `${cols.length} fields` : (dr.schema?.bytes ? `${dr.schema.bytes}B` : ''),
        path: defPath,
        line: 1,
        splitTargetPath: defPath && defPath !== normalizePath(activePath) ? defPath : '',
        summary: dr.summary || `${isIms ? 'IMS segment' : 'DB2 table'} ${dr.name}.`,
        kvs: [
          ...(dr.schema?.database ? [['Database', dr.schema.database]] : []),
          ...(dr.schema?.pk?.length ? [['Primary Key', dr.schema.pk.join(', ')]] : []),
          ...(writers.length ? [['Writers', `${writers.length} · ${writers.slice(0, 5).join(', ')}`]] : []),
          ...(readers.length ? [['Readers', `${readers.length} · ${readers.slice(0, 5).join(', ')}`]] : []),
        ],
        children: cols,
        childrenLabel: isIms ? 'Segment Fields' : 'Columns',
        graphLink: { type: 'lineage', store: dr.name, storeKind: isIms ? 'ims' : 'table', crudQuery: dr.name },
      };
    }

    // 3. Transaction / Route match (G.routes)
    const routeHit = gIdx.routesByTran.get(up);
    if (routeHit) {
      const r = routeHit.route;
      const progPath = normalizePath(r.f || '');
      const progFile = progPath ? gIdx.filesByPath.get(progPath) : null;
      const tier = getRuntimeTierInfo(up) || getRuntimeTierInfo(progFile?.name || '', progFile);
      return {
        name: String(r.p).toUpperCase(),
        searchQuery: String(r.p).toUpperCase(),
        kind: 'transaction',
        kindBadge: `${r.m || 'CICS'} TRAN`,
        kindClass: 'is-screen',
        language: 'CICS',
        sigBadge: progFile?.name || baseName(progPath),
        tier,
        path: progPath,
        line: Number(r.l) || 1,
        splitTargetPath: progPath && progPath !== normalizePath(activePath) ? progPath : '',
        splitTargetLine: Number(r.l) || 1,
        summary: [r.name, r.d].filter(Boolean).join(' — ') || `Online transaction ${r.p} starting ${progPath}.`,
        kvs: [
          ...(progPath ? [['Entry Program', `${progFile?.name || baseName(progPath)} (${progPath})`]] : []),
        ],
        graphLink: { type: 'map', mapId: `r:${routeHit.idx}`, impactTarget: progPath ? `f:${progPath}` : '' },
      };
    }

    // 4. Repository File match (G.files: programs, copybooks, macros, JCL jobs/PROCs, BMS, DBD/PSB/CSD/DDL, REXX)
    const normCand = normalizePath(clean);
    const directFile = gIdx.filesByPath.get(normCand) || gIdx.filesByPath.get(up);
    const fileCandidates = directFile ? [directFile] : (gIdx.filesByName.get(up) || []);
    const matchedFile = fileCandidates.find((f) => normalizePath(f.p) !== normalizePath(activePath)) || fileCandidates[0] || null;
    if (matchedFile) {
      const fp = normalizePath(matchedFile.p);
      const fKind = String(matchedFile.kind || 'file').toLowerCase();
      const fLang = detectLanguage(matchedFile.l, fp);
      const callers = (gIdx.callersByPath.get(fp) || []).map((cp) => gIdx.filesByPath.get(cp)?.name || baseName(cp));
      const callees = (gIdx.calleesByPath.get(fp) || []).map((cp) => gIdx.filesByPath.get(cp)?.name || baseName(cp));
      const includers = (gIdx.includersByPath.get(fp) || []).map((cp) => gIdx.filesByPath.get(cp)?.name || baseName(cp));
      const cx = G.code?.[fp]?.complexity;
      const tier = getRuntimeTierInfo(matchedFile.name || stemOf(fp), matchedFile);
      const kindBadgeMap = {
        program: `${fLang} PROGRAM`,
        copybook: `${fLang} COPYBOOK`,
        job: 'JCL JOB',
        proc: 'JCL PROC',
        exec: 'REXX EXEC',
        bms: 'BMS MAPSET',
        mfs: 'IMS MFS',
        csd: 'CICS CSD',
        dbd: 'IMS DBD',
        psb: 'IMS PSB',
        ddl: 'DB2 DDL',
      };
      return {
        name: matchedFile.name || stemOf(fp),
        searchQuery: matchedFile.name || stemOf(fp),
        kind: 'graph_file',
        kindBadge: kindBadgeMap[fKind] || `${fLang} ${fKind.toUpperCase()}`,
        kindClass: ['copybook', 'dbd', 'psb', 'ddl'].includes(fKind) ? 'is-data' : (['bms', 'mfs', 'csd'].includes(fKind) ? 'is-screen' : 'is-proc'),
        language: fLang,
        sigBadge: [matchedFile.loc ? `${matchedFile.loc} LOC` : '', cx?.max ? `max cx ${cx.max}` : ''].filter(Boolean).join(' · '),
        tier,
        path: fp,
        line: 1,
        splitTargetPath: fp !== normalizePath(activePath) ? fp : '',
        summary: matchedFile.d || `${kindBadgeMap[fKind] || fKind} at ${fp}.`,
        kvs: [
          ['Path', fp],
          ...(callers.length ? [['Called by', `${callers.length} · ${callers.slice(0, 5).join(', ')}`]] : []),
          ...(callees.length ? [['Calls', `${callees.length} · ${callees.slice(0, 5).join(', ')}`]] : []),
          ...(includers.length ? [['Included by', `${includers.length} · ${includers.slice(0, 5).join(', ')}`]] : []),
        ],
        graphLink: { type: 'impact', target: `f:${fp}`, mapId: `f:${fp}` },
      };
    }

    // 5. Screen match (G.screens)
    const scList = gIdx.screensByCode.get(up);
    if (scList && scList.length) {
      const sc = scList[0];
      const progPath = normalizePath(sc.file || '');
      return {
        name: sc.url || up,
        searchQuery: up,
        kind: 'screen',
        kindBadge: '3270 SCREEN',
        kindClass: 'is-screen',
        language: 'ONLINE',
        sigBadge: Array.isArray(sc.tags) ? sc.tags.join(' · ') : '',
        path: progPath,
        line: 1,
        splitTargetPath: progPath && progPath !== normalizePath(activePath) ? progPath : '',
        summary: [sc.name, sc.summary].filter(Boolean).join(' — ') || `Online screen ${up}.`,
        kvs: progPath ? [['Program', progPath]] : [],
        graphLink: progPath ? { type: 'map', mapId: `f:${progPath}`, impactTarget: `f:${progPath}` } : null,
      };
    }

    // 6. External store node fallback (G.links / G.code stores not in G.datasets or G.devres)
    const stFallback = gIdx.storeUsers.get(dsBase);
    if (stFallback && (stFallback.readers.size || stFallback.writers.size)) {
      const readers = [...stFallback.readers];
      const writers = [...stFallback.writers];
      return {
        name: stFallback.name,
        searchQuery: stFallback.name,
        kind: stFallback.kind,
        kindBadge: stFallback.kind === 'table' ? 'DB2 TABLE' : (stFallback.kind === 'ims' ? 'IMS STORE' : 'DATASET'),
        kindClass: 'is-data',
        language: 'WORKSPACE',
        sigBadge: `${writers.length}W / ${readers.length}R`,
        path: '',
        line: 0,
        summary: `Workspace data store ${stFallback.name} referenced across ${writers.length + readers.length} component(s).`,
        kvs: [
          ...(writers.length ? [['Writers', `${writers.length} · ${writers.slice(0, 5).join(', ')}`]] : []),
          ...(readers.length ? [['Readers', `${readers.length} · ${readers.slice(0, 5).join(', ')}`]] : []),
        ],
        graphLink: { type: 'lineage', store: stFallback.name, storeKind: stFallback.kind, crudQuery: stFallback.name, mapId: stFallback.nodeId },
      };
    }

    return null;
  }

  // ---------- Unified Client Extraction Entry Point ----------
  function extractClientSymbols(lines, path = '', startLine = 1, langHint = '', analysis = null) {
    const normPath = normalizePath(path);
    const list = Array.isArray(lines) ? lines : [];
    const baseLine = Number(startLine) || 1;
    let lang = detectLanguage(langHint, normPath);
    if (lang === 'TEXT' && !normPath && list.length) {
      lang = sniffLanguageFromLines(list);
    }

    if (lang === 'COBOL') {
      const symbols = extractCobolDataItems(list, normPath, baseLine);
      augmentCobolExtraSymbols(list, normPath, baseLine, symbols, analysis);
      return {
        path: normPath,
        language: 'COBOL',
        symbols,
        lineContext: {},
        copybooksLoaded: 0,
        count: Object.keys(symbols).length,
        source: 'client',
      };
    }

    let extracted = { symbols: {}, lineContext: {} };
    if (lang === 'JCL') extracted = extractJclClientSymbols(list, normPath, baseLine);
    else if (lang === 'PL/I') extracted = extractPliClientSymbols(list, normPath, baseLine);
    else if (lang === 'HLASM') extracted = extractHlasmClientSymbols(list, normPath, baseLine);
    else if (lang === 'SQL') extracted = extractSqlClientSymbols(list, normPath, baseLine);
    else if (lang === 'BMS' || lang === 'MFS') extracted = extractBmsMfsClientSymbols(list, normPath, baseLine, lang);
    else if (lang === 'DBD' || lang === 'PSB') extracted = extractImsDbdPsbClientSymbols(list, normPath, baseLine, lang);
    else if (lang === 'CSD') extracted = extractCsdClientSymbols(list, normPath, baseLine);
    else if (lang === 'REXX') extracted = extractRexxClientSymbols(list, normPath, baseLine);

    return {
      path: normPath,
      language: lang,
      symbols: extracted.symbols || {},
      symbolics: extracted.symbolics || null,
      lineContext: extracted.lineContext || {},
      copybooksLoaded: 0,
      count: Object.keys(extracted.symbols || {}).length,
      source: 'client',
    };
  }

  function looksLikeRepoPath(raw) {
    const s = String(raw || '').trim();
    if (!s || /\s/.test(s) || s === 'live' || s === 'client' || s.includes(';') || s.includes('=')) return false;
    const norm = normalizePath(s);
    if (ensureWorkspaceGraphIndex().filesByPath.has(norm)) return true;
    return norm.includes('/') || /^[A-Za-z0-9_./-]+\.[A-Za-z0-9]{1,8}$/.test(norm);
  }

  function normalizeServerAttributes(attrs) {
    const kvs = [];
    const chips = [];
    if (!attrs) return { kvs, chips };
    if (Array.isArray(attrs)) {
      for (const a of attrs) {
        if (typeof a === 'string' && a.trim()) {
          chips.push(a.trim());
        } else if (a && typeof a === 'object') {
          const k = String(a.label || a.key || a.name || '').trim();
          const v = String(a.value ?? '').trim();
          if (k && v) kvs.push([k, v]);
          else if (k || v) chips.push(k || v);
        }
      }
    } else if (typeof attrs === 'object') {
      for (const [k, val] of Object.entries(attrs)) {
        if (val === undefined || val === null || val === '' || val === false) continue;
        if (Array.isArray(val)) {
          if (val.length) kvs.push([k, val.map(String).join(', ')]);
        } else if (val === true) {
          chips.push(k);
        } else {
          kvs.push([k, String(val)]);
        }
      }
    }
    return { kvs, chips };
  }

  function normalizeSymbolMap(rawSymbols, defaultLang = 'COBOL', defaultPath = '') {
    const out = {};
    if (!rawSymbols || typeof rawSymbols !== 'object') return out;
    for (const [k, v] of Object.entries(rawSymbols)) {
      if (!v || typeof v !== 'object') continue;
      const up = String(v.name || k || '').trim().toUpperCase();
      if (!up) continue;

      const isCobolData = Boolean(
        v.level !== undefined && v.level !== null && String(v.level).trim() !== ''
        && (!v.kind || v.kind === 'data_item' || v.kind === 'condition'),
      );

      if (isCobolData) {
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
          path: normalizePath(v.path || defaultPath || ''),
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
        continue;
      }

      // Universal non-COBOL / extended symbol shape:
      // { name, kind, line, endLine, source, signature, summary, attributes, children }
      const rawKind = String(v.kind || 'symbol').trim();
      const srcField = String(v.source || '').trim();
      const resolvedPath = normalizePath(v.path || (looksLikeRepoPath(srcField) ? srcField : '') || defaultPath || '');
      const sourceSnippet = (!looksLikeRepoPath(srcField) && srcField && srcField !== 'live' && srcField !== 'client')
        ? srcField
        : '';
      const { kvs: attrKvs, chips: attrChips } = normalizeServerAttributes(v.attributes);
      const existingKvs = Array.isArray(v.kvs) ? v.kvs : [];
      const children = Array.isArray(v.children)
        ? v.children.map((ch) => {
          if (typeof ch === 'string') return ch;
          if (ch && typeof ch === 'object') {
            return [ch.name, ch.signature || ch.type || ch.kind].filter(Boolean).join(' ');
          }
          return '';
        }).filter(Boolean)
        : [];

      const kindLow = rawKind.toLowerCase();
      const kindClass = /table|column|dataset|dd|file|segm|field|dbd|pcb|dsect|var|struct|dcl|storage|copy|include/.test(kindLow)
        ? 'is-data'
        : (/map|bms|mfs|screen|tran/.test(kindLow) ? 'is-screen' : (/reg|equ|sym|disp|cond|util|macro/.test(kindLow) ? 'is-asm' : 'is-proc'));

      out[up] = {
        ...v,
        name: String(v.name || k || up).trim(),
        kind: rawKind,
        kindBadge: v.kindBadge || `${defaultLang !== 'TEXT' ? defaultLang + ' ' : ''}${rawKind.replace(/_/g, ' ')}`.toUpperCase(),
        kindClass: v.kindClass || kindClass,
        language: String(v.language || defaultLang || ''),
        path: resolvedPath,
        line: Number(v.line) || 0,
        endLine: Number(v.endLine) || 0,
        signature: String(v.signature || sourceSnippet || ''),
        summary: String(v.summary || ''),
        kvs: existingKvs.length ? existingKvs : attrKvs,
        metaChips: Array.isArray(v.metaChips) ? v.metaChips : attrChips,
        children,
        childrenLabel: v.childrenLabel || 'Members',
      };
    }
    return out;
  }

  function mergeClientAndServerEntries(clientEntry, liveEntry) {
    if (!clientEntry) return liveEntry;
    if (!liveEntry) return clientEntry;
    const mergedSymbols = { ...(clientEntry.symbols || {}) };
    for (const [k, liveSym] of Object.entries(liveEntry.symbols || {})) {
      const cliSym = mergedSymbols[k];
      if (!cliSym || liveSym.level) {
        mergedSymbols[k] = liveSym;
      } else {
        mergedSymbols[k] = {
          ...cliSym,
          ...liveSym,
          kindBadge: cliSym.kindBadge || liveSym.kindBadge,
          kindClass: cliSym.kindClass || liveSym.kindClass,
          sigBadge: cliSym.sigBadge || liveSym.sigBadge,
          summary: liveSym.summary || cliSym.summary,
          signature: liveSym.signature || cliSym.signature,
          kvs: (Array.isArray(cliSym.kvs) && cliSym.kvs.length) ? cliSym.kvs : (liveSym.kvs || []),
          metaChips: (Array.isArray(liveSym.metaChips) && liveSym.metaChips.length) ? liveSym.metaChips : (cliSym.metaChips || []),
          children: (Array.isArray(liveSym.children) && liveSym.children.length) ? liveSym.children : (cliSym.children || []),
          risk: cliSym.risk || liveSym.risk || '',
          graphLink: cliSym.graphLink || liveSym.graphLink || null,
          splitTargetPath: cliSym.splitTargetPath || liveSym.splitTargetPath || '',
          openParaTree: Boolean(cliSym.openParaTree || liveSym.openParaTree),
        };
      }
    }
    return {
      ...clientEntry,
      ...liveEntry,
      symbols: mergedSymbols,
      symbolics: clientEntry.symbolics || null,
      lineContext: clientEntry.lineContext || {},
      count: Object.keys(mergedSymbols).length,
      source: 'live',
    };
  }

  async function loadSymbolsForPath(path, lines = null, startLine = 1, langHint = '', analysis = null) {
    ensureCacheFresh();
    const normPath = normalizePath(path);
    if (!normPath) return null;

    const cached = lruGet(state.symbolCache, normPath);
    if (cached && (cached.source === 'live' || !getServer()?.sourceSymbols)) {
      return cached;
    }

    const vs = getViewerState();
    const effLines = Array.isArray(lines) && lines.length
      ? lines
      : (vs && vs.path === normPath && vs.lines.length ? vs.lines : (vs && vs.splitPath === normPath && vs.splitLines.length ? vs.splitLines : null));
    const effStart = Number(startLine) || (vs && vs.path === normPath ? vs.startLine : (vs && vs.splitPath === normPath ? vs.splitStartLine : 1));
    const effLang = langHint || (vs && vs.path === normPath ? vs.language : (vs && vs.splitPath === normPath ? vs.splitLanguage : ''));
    const effAnalysis = analysis || (vs && vs.path === normPath ? vs.analysis : null);

    let clientBase = cached && cached.source === 'client' ? cached : null;
    if (!clientBase && Array.isArray(effLines) && effLines.length) {
      clientBase = extractClientSymbols(effLines, normPath, effStart, effLang, effAnalysis);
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
            const detLang = detectLanguage(payload.language || effLang, payload.path || normPath);
            const liveOnly = {
              path: normalizePath(payload.path || normPath),
              language: String(payload.language || detLang || 'COBOL'),
              symbols: normalizeSymbolMap(payload.symbols, detLang, payload.path || normPath),
              copybooksLoaded: Array.isArray(payload.copybooksLoaded)
                ? payload.copybooksLoaded.length
                : (Number(payload.copybooksLoaded) || 0),
              count: Number(payload.count) || Object.keys(payload.symbols).length,
              source: 'live',
            };
            const merged = mergeClientAndServerEntries(clientBase, liveOnly);
            lruSet(state.symbolCache, normPath, merged, MAX_SYMBOL_CACHE);
            return merged;
          }
        } catch {
          /* fall through to client-side extraction */
        } finally {
          state.symbolInFlight.delete(normPath);
        }
        if (clientBase) {
          lruSet(state.symbolCache, normPath, clientBase, MAX_SYMBOL_CACHE);
          return clientBase;
        }
        return cached || null;
      })();
      state.symbolInFlight.set(normPath, p);
      return p;
    }

    if (clientBase) {
      lruSet(state.symbolCache, normPath, clientBase, MAX_SYMBOL_CACHE);
      return clientBase;
    }
    return cached || null;
  }

  function getCachedSymbolsSync(path, lines = null, startLine = 1, langHint = '', analysis = null) {
    ensureCacheFresh();
    const normPath = normalizePath(path);
    if (!normPath) return null;
    const cached = lruGet(state.symbolCache, normPath);
    if (cached) return cached;
    if (Array.isArray(lines) && lines.length) {
      const extracted = extractClientSymbols(lines, normPath, startLine, langHint, analysis);
      lruSet(state.symbolCache, normPath, extracted, MAX_SYMBOL_CACHE);
      return extracted;
    }
    return null;
  }

  function lookupSymbol(name, pathOrOpts = null) {
    const raw = String(name || '').trim();
    const up = raw.toUpperCase();
    if (!up) return null;
    const vs = getViewerState();
    let path = '';
    let lines = null;
    let startLine = 1;
    let langHint = '';
    let analysis = null;
    if (typeof pathOrOpts === 'string') {
      path = normalizePath(pathOrOpts);
      if (vs && vs.path === path) {
        lines = vs.lines;
        startLine = vs.startLine;
        langHint = vs.language;
        analysis = vs.analysis;
      } else if (vs && vs.splitPath === path) {
        lines = vs.splitLines;
        startLine = vs.splitStartLine;
        langHint = vs.splitLanguage;
      }
    } else if (pathOrOpts && typeof pathOrOpts === 'object') {
      path = normalizePath(pathOrOpts.path || vs?.path || '');
      lines = Array.isArray(pathOrOpts.lines) ? pathOrOpts.lines : (vs?.lines || null);
      startLine = Number(pathOrOpts.startLine) || vs?.startLine || 1;
      langHint = String(pathOrOpts.language || vs?.language || '');
      analysis = pathOrOpts.analysis || vs?.analysis || null;
    } else if (vs) {
      path = vs.path;
      lines = vs.lines;
      startLine = vs.startLine;
      langHint = vs.language;
      analysis = vs.analysis;
    }
    const entry = getCachedSymbolsSync(path, lines, startLine, langHint, analysis);
    if (entry && entry.symbols) {
      if (entry.symbols[up]) return entry.symbols[up];
      const stripped = up.replace(/^[&%:]+|\.$/g, '');
      if (stripped && entry.symbols[stripped]) return entry.symbols[stripped];
    }
    if (vs && vs.path && vs.path !== path) {
      const primary = getCachedSymbolsSync(vs.path, vs.lines, vs.startLine, vs.language, vs.analysis);
      if (primary && primary.symbols && primary.symbols[up]) return primary.symbols[up];
    }
    const lang = detectLanguage(langHint, path);
    return resolveWorkspaceGraphEntity(up, path, lang);
  }

  // ---------- Feature 1: Universal Multi-Language Hover Resolution ----------
  function extractTokenAtOffset(text, offset) {
    const s = String(text ?? '');
    if (!s) return '';
    let pos = Math.max(0, Math.min(Number(offset) || 0, s.length));
    const isWord = (ch) => /[A-Za-z0-9_$@#-]/.test(ch);
    if (pos >= s.length || !isWord(s[pos])) {
      if (pos > 0 && isWord(s[pos - 1])) pos -= 1;
      else return '';
    }
    let start = pos;
    let end = pos;
    while (start > 0 && isWord(s[start - 1])) start -= 1;
    while (end < s.length && isWord(s[end])) end += 1;
    if (start > 0 && (s[start - 1] === '&' || s[start - 1] === '%')) {
      start -= 1;
      if (start > 0 && s[start] === '&' && s[start - 1] === '&') start -= 1;
    }
    const tok = s.slice(start, end).replace(/^-+|-+$/g, '');
    if (!tok || !/[A-Za-z]/.test(tok)) return '';
    return tok.toUpperCase();
  }

  function extractCompoundAtOffset(text, offset) {
    const s = String(text ?? '');
    if (!s) return '';
    let pos = Math.max(0, Math.min(Number(offset) || 0, s.length));
    const isComp = (ch) => /[A-Za-z0-9_$@#&%./+-]/.test(ch);
    if (pos >= s.length || !isComp(s[pos])) {
      if (pos > 0 && isComp(s[pos - 1])) pos -= 1;
      else return '';
    }
    let start = pos;
    let end = pos;
    while (start > 0 && isComp(s[start - 1])) start -= 1;
    while (end < s.length && isComp(s[end])) end += 1;
    // Include trailing GDG generation or member '(+1)' / '(0)' / '(-1)' when directly attached
    if (s[end] === '(') {
      const close = s.indexOf(')', end);
      if (close > end && close - end <= 10 && /^[+-]?\d+$/.test(s.slice(end + 1, close).trim())) {
        end = close + 1;
      }
    } else if (start > 0 && s[start - 1] === '(' && s[end] === ')') {
      let bStart = start - 1;
      while (bStart > 0 && /[A-Za-z0-9_$@#&%.]/.test(s[bStart - 1])) bStart -= 1;
      if (bStart < start - 1) {
        start = bStart;
        end += 1;
      }
    }
    return s.slice(start, end).replace(/^[./+-]+|[.,;:/+-]+$/g, '');
  }

  function computeNodeOffsetInCode(codeEl, targetNode, innerOffset = 0) {
    if (!codeEl || !targetNode || !codeEl.childNodes) return -1;
    let acc = 0;
    let found = false;
    const walk = (node) => {
      if (found || !node) return;
      if (node === targetNode) {
        acc += Math.max(0, Number(innerOffset) || 0);
        found = true;
        return;
      }
      if (node.nodeType === 3) {
        acc += String(node.nodeValue || '').length;
        return;
      }
      const kids = node.childNodes || [];
      if (!kids.length && typeof node.textContent === 'string' && node !== codeEl) {
        acc += node.textContent.length;
        return;
      }
      for (const c of kids) {
        walk(c);
        if (found) return;
      }
    };
    walk(codeEl);
    return found ? acc : -1;
  }

  function extractHoverContextFromEvent(e, codeEl, symbolMap) {
    const target = e && e.target;
    const lineText = String(codeEl?.textContent || target?.textContent || '');
    const rowEl = codeEl && typeof codeEl.closest === 'function' ? codeEl.closest('.zl-cv-row') : null;
    const lineNo = Number(rowEl?.dataset?.line || rowEl?.getAttribute?.('data-line')) || 0;

    // 1. Explicit data-symbol or synthetic test override
    const explicit = target?.dataset?.symbol || target?.getAttribute?.('data-symbol') || e?.detail?.symbol || '';
    if (explicit) {
      const symStr = String(explicit).trim();
      const idx = lineText.toUpperCase().indexOf(symStr.toUpperCase());
      return {
        word: symStr.toUpperCase(),
        compound: idx >= 0 ? extractCompoundAtOffset(lineText, idx + 1) : symStr,
        lineText,
        lineOffset: idx >= 0 ? idx : 0,
        lineNo,
      };
    }

    const explicitOffset = e?.detail?.offset ?? target?.dataset?.offset ?? target?.getAttribute?.('data-offset');
    if (explicitOffset !== undefined && explicitOffset !== null && explicitOffset !== '') {
      const off = Number(explicitOffset) || 0;
      return {
        word: extractTokenAtOffset(lineText, off),
        compound: extractCompoundAtOffset(lineText, off),
        lineText,
        lineOffset: off,
        lineNo,
      };
    }

    // 2. Native caret hit-testing on text nodes
    const x = typeof e?.clientX === 'number' ? e.clientX : null;
    const y = typeof e?.clientY === 'number' ? e.clientY : null;
    if (x !== null && y !== null && typeof document !== 'undefined') {
      try {
        let hitNode = null;
        let hitOff = 0;
        if (typeof document.caretPositionFromPoint === 'function') {
          const cp = document.caretPositionFromPoint(x, y);
          if (cp && cp.offsetNode && cp.offsetNode.nodeType === 3) {
            hitNode = cp.offsetNode;
            hitOff = cp.offset;
          }
        } else if (typeof document.caretRangeFromPoint === 'function') {
          const range = document.caretRangeFromPoint(x, y);
          if (range && range.startContainer && range.startContainer.nodeType === 3) {
            hitNode = range.startContainer;
            hitOff = range.startOffset;
          }
        }
        if (hitNode) {
          const w = extractTokenAtOffset(hitNode.nodeValue, hitOff);
          const lineOff = computeNodeOffsetInCode(codeEl, hitNode, hitOff);
          const fullOff = lineOff >= 0 ? lineOff : hitOff;
          const fullText = lineOff >= 0 ? lineText : String(hitNode.nodeValue || '');
          const word = w || extractTokenAtOffset(fullText, fullOff);
          if (word) {
            return {
              word,
              compound: extractCompoundAtOffset(fullText, fullOff) || word,
              lineText: fullText,
              lineOffset: fullOff,
              lineNo,
            };
          }
        }
      } catch {
        /* ignore caret errors in synthetic or detached DOM */
      }
    }

    // 3. Fallback: inspect hovered span textContent (e.g. .zl-tok-* or .zl-cv-xref)
    const txt = String(target?.textContent || '').trim();
    if (!txt) return { word: '', compound: '', lineText, lineOffset: 0, lineNo };
    const spanOff = target && target !== codeEl ? computeNodeOffsetInCode(codeEl, target, 0) : -1;
    const cleanSingle = txt.replace(/^[:('"]+|[:,;.)'"]+$/g, '');
    if (/^[&%]?[A-Za-z0-9_$@#][A-Za-z0-9_$@#.-]*(?:\([+-]?\d+\))?$/.test(cleanSingle) && /[A-Za-z]/.test(cleanSingle)) {
      const off = spanOff >= 0 ? spanOff : Math.max(0, lineText.indexOf(cleanSingle));
      return {
        word: cleanSingle.replace(/\([+-]?\d+\)$/, '').toUpperCase(),
        compound: (off >= 0 && lineText ? extractCompoundAtOffset(lineText, off + 1) : '') || cleanSingle,
        lineText,
        lineOffset: Math.max(0, off),
        lineNo,
      };
    }

    if (symbolMap && typeof symbolMap === 'object') {
      const words = txt.match(/[&%]?[A-Za-z_$@#][A-Za-z0-9_$@#-]*/g) || [];
      for (const w of words) {
        const up = w.toUpperCase();
        if (symbolMap[up]) {
          const off = lineText.toUpperCase().indexOf(up);
          return {
            word: up,
            compound: off >= 0 ? extractCompoundAtOffset(lineText, off + 1) : up,
            lineText,
            lineOffset: Math.max(0, off),
            lineNo,
          };
        }
      }
    }
    return { word: '', compound: '', lineText, lineOffset: 0, lineNo };
  }

  function isOffsetWithinMatch(match, offset, word, matchGroupStr = '') {
    if (!match) return false;
    const start = match.index;
    const end = start + match[0].length;
    if (offset >= start && offset <= end) return true;
    if (word && matchGroupStr && matchGroupStr.toUpperCase().includes(word)) return true;
    return false;
  }

  function resolveContextualDirective(ctx, lang, activePath, entry) {
    const word = String(ctx.word || '').toUpperCase();
    const compound = String(ctx.compound || '').toUpperCase();
    const lineText = String(ctx.lineText || '');
    const offset = Number(ctx.lineOffset) || 0;
    const lineNo = Number(ctx.lineNo) || 0;
    const symbolMap = entry?.symbols || {};
    const symbolics = entry?.symbolics || null;
    const lineInfo = (lineNo && entry?.lineContext && entry.lineContext[lineNo]) || null;

    if (!word && !compound) return null;

    // --- JCL contextual clauses ---
    if (lang === 'JCL') {
      if (lineText.trimStart().startsWith('//*')) return null;

      // 1. &SYMBOLIC parameter (defined in file or z/OS built-in system symbol)
      if (word.startsWith('&') && !word.startsWith('&&')) {
        const symToken = word;
        if (symToken && symbolMap[symToken]) return symbolMap[symToken];
        const sysSyms = {
          '&SYSUID': 'z/OS System Symbol — TSO/batch user ID submitting the job.',
          '&JOBNAME': 'z/OS System Symbol — Name of the currently executing JES job.',
          '&LYYMMDD': 'z/OS System Symbol — Local date in YYMMDD format.',
          '&YYMMDD': 'z/OS System Symbol — UTC/system date in YYMMDD format.',
          '&SYSDATE': 'z/OS System Symbol — Current system date.',
        };
        if (symToken && sysSyms[symToken]) {
          return {
            name: symToken,
            searchQuery: symToken.slice(1),
            kind: 'symbolic',
            kindBadge: 'SYSTEM SYMBOL',
            kindClass: 'is-asm',
            language: 'JCL',
            path: activePath,
            line: lineNo,
            summary: sysSyms[symToken],
          };
        }
      }

      // 2. DISP=(...) clause
      const dispM = /\bDISP=(\([^)]*\)|[A-Za-z]+)/i.exec(lineText);
      if (dispM && (word === 'DISP' || isOffsetWithinMatch(dispM, offset, ''))) {
        const d = decodeJclDisp(dispM[1]);
        return {
          name: d.raw,
          searchQuery: 'DISP=',
          kind: 'disp',
          kindBadge: 'JCL DISPOSITION',
          kindClass: 'is-asm',
          language: 'JCL',
          path: activePath,
          line: lineNo,
          summary: d.summary,
          kvs: [
            ['Initial', d.statusDesc],
            ['Normal End', d.normalDesc],
            ['ABEND', d.abnormalDesc],
          ],
          risk: d.risk,
        };
      }

      // 3. COND=(...) clause or // IF ... THEN guard
      const condM = /\bCOND=(\([^)]*(?:\([^)]*\)[^)]*)*\)|[A-Za-z0-9]+)/i.exec(lineText);
      if (condM && (word === 'COND' || isOffsetWithinMatch(condM, offset, ''))) {
        const c = decodeJclCond(condM[1]);
        return {
          name: c.raw,
          searchQuery: 'COND=',
          kind: 'cond',
          kindBadge: 'JCL STEP GUARD',
          kindClass: 'is-asm',
          language: 'JCL',
          path: activePath,
          line: lineNo,
          summary: c.summary,
          kvs: c.kvs,
        };
      }
      const ifM = /^\/\/[A-Za-z0-9$@#.]*\s+IF\s+(.+?)\s+THEN\b/i.exec(lineText.trim());
      if (ifM && (word === 'IF' || word === 'THEN' || word === 'RC' || word === 'ABEND')) {
        return {
          name: `IF ${ifM[1].trim()}`,
          searchQuery: ifM[1].trim(),
          kind: 'cond',
          kindBadge: 'JCL IF GUARD',
          kindClass: 'is-asm',
          language: 'JCL',
          path: activePath,
          line: lineNo,
          summary: `JCL conditional execution block — subsequent steps up to ELSE/ENDIF execute only when (${ifM[1].trim()}) evaluates to TRUE.`,
        };
      }

      // 4. DSN=... / DSNAME=... dataset (including dotted PROD.CUST.MASTER & GDG (+1)/(0))
      const dsnM = /\b(?:DSN|DSNAME)=('(?:''|[^'])*'|[^,\s]+)/i.exec(lineText);
      if (dsnM && (word === 'DSN' || word === 'DSNAME' || isOffsetWithinMatch(dsnM, offset, ''))) {
        const dsnInfo = decodeJclDsn(dsnM[1], symbolics);
        const wsDs = !dsnInfo.isTemp ? resolveWorkspaceGraphEntity(dsnInfo.expandedBase, activePath, 'JCL') : null;
        const kvs = [];
        if (dsnInfo.expandedBase !== dsnInfo.base) kvs.push(['Expanded DSN', dsnInfo.expandedBase]);
        if (dsnInfo.gdgDesc) kvs.push(['GDG', dsnInfo.gdgDesc]);
        if (dsnInfo.member) kvs.push(['PDS Member', dsnInfo.member]);
        if (wsDs?.kvs?.length) kvs.push(...wsDs.kvs);
        return {
          name: dsnInfo.isGdg ? `${dsnInfo.expandedBase}(${dsnInfo.gdgGen})` : dsnInfo.expandedBase,
          searchQuery: dsnInfo.expandedBase,
          kind: 'dataset',
          kindBadge: dsnInfo.isTemp ? 'TEMP DATASET' : (dsnInfo.isGdg ? 'GDG DATASET' : 'JCL DATASET'),
          kindClass: 'is-data',
          language: 'JCL',
          sigBadge: wsDs?.sigBadge || (dsnInfo.isGdg ? `GDG ${dsnInfo.gdgGen}` : ''),
          path: wsDs?.path || '',
          line: wsDs?.line || 0,
          splitTargetPath: wsDs?.splitTargetPath || '',
          splitTargetLine: wsDs?.splitTargetLine || 1,
          summary: dsnInfo.isTemp
            ? `Job-scoped temporary dataset ${dsnInfo.raw} (automatically deleted when the job completes).`
            : (wsDs?.summary || `z/OS dataset ${dsnInfo.expandedBase}${dsnInfo.gdgDesc ? ` — ${dsnInfo.gdgDesc}` : ''}.`),
          kvs,
          graphLink: !dsnInfo.isTemp ? { type: 'lineage', store: dsnInfo.expandedBase, storeKind: 'dataset', crudQuery: dsnInfo.expandedBase } : null,
        };
      }

      // 5. z/OS Utilities (IDCAMS, SORT, DFSORT, IEBGENER, IEFBR14, IKJEFT01, DFHCSDUP, DFSRRC00, ...)
      if (ZOS_UTILITIES[word]) {
        const u = ZOS_UTILITIES[word];
        return {
          name: word,
          searchQuery: word,
          kind: 'utility',
          kindBadge: 'Z/OS UTILITY',
          kindClass: 'is-asm',
          language: 'JCL',
          sigBadge: 'IBM SYSTEM',
          path: '',
          line: 0,
          summary: `${u.title} — ${u.summary}`,
          kvs: u.dds ? [['Standard DDs', u.dds]] : [],
          risk: u.hint || '',
        };
      }

      // 6. PGM=NAME / PROC=NAME target
      const pgmM = /\b(PGM|PROC)=([A-Za-z0-9$@#_-]+)/i.exec(lineText);
      if (pgmM && (word === pgmM[2].toUpperCase() || word === pgmM[1].toUpperCase())) {
        const kind = pgmM[1].toUpperCase();
        const tgt = pgmM[2].toUpperCase();
        if (kind === 'PGM' && ZOS_UTILITIES[tgt]) {
          const u = ZOS_UTILITIES[tgt];
          return {
            name: tgt,
            searchQuery: tgt,
            kind: 'utility',
            kindBadge: 'Z/OS UTILITY',
            kindClass: 'is-asm',
            language: 'JCL',
            sigBadge: 'PGM=' + tgt,
            summary: `${u.title} — ${u.summary}`,
            kvs: u.dds ? [['Standard DDs', u.dds]] : [],
            risk: u.hint || '',
          };
        }
        const ws = resolveWorkspaceGraphEntity(tgt, activePath, 'JCL');
        if (ws) return ws;
        return {
          name: tgt,
          searchQuery: tgt,
          kind: kind === 'PROC' ? 'proc_ref' : 'program_ref',
          kindBadge: kind === 'PROC' ? 'JCL PROC TARGET' : 'JCL PGM TARGET',
          kindClass: 'is-proc',
          language: 'JCL',
          path: '',
          line: 0,
          summary: `${kind === 'PROC' ? 'JCL Procedure' : 'Batch Program'} ${tgt} executed at${lineNo ? ` L${lineNo}` : ' this step'} (not found in scanned repository files).`,
        };
      }
    }

    // --- HLASM contextual registers, mnemonics, and storage specs ---
    if (lang === 'HLASM') {
      if (lineText.trimStart().startsWith('*') || lineText.trimStart().startsWith('.*')) return null;

      // Register R0-R15 (combine with file EQU if defined)
      if (HLASM_REGISTERS[word]) {
        if (symbolMap[word]) return symbolMap[word];
        const r = HLASM_REGISTERS[word];
        return {
          name: word,
          searchQuery: word,
          kind: 'register',
          kindBadge: `REGISTER ${r.num}`,
          kindClass: 'is-asm',
          language: 'HLASM',
          sigBadge: 'z/OS LINKAGE',
          path: '',
          line: 0,
          summary: `${r.role} — ${r.detail}`,
        };
      }

      // Storage spec on DS/DC line (e.g. hovering 18F, CL8, PL4)
      if (lineInfo?.storageCard && word !== 'DS' && word !== 'DC') {
        const specTry = decodeHlasmStorageSpec(word);
        if (specTry) return lineInfo.storageCard;
      }
      if (/\b(?:DS|DC)\s+/i.test(lineText) && word !== 'DS' && word !== 'DC' && !symbolMap[word]) {
        const specTry = decodeHlasmStorageSpec(word);
        if (specTry) {
          return {
            name: specTry.spec,
            searchQuery: specTry.spec,
            kind: 'storage',
            kindBadge: 'HLASM STORAGE',
            kindClass: 'is-data',
            language: 'HLASM',
            sigBadge: specTry.label,
            path: activePath,
            line: lineNo,
            summary: `Assembler storage descriptor ${specTry.spec}: ${specTry.label}.`,
          };
        }
      }

      if (HLASM_MNEMONICS[word] && !symbolMap[word]) {
        return {
          name: word,
          searchQuery: word,
          kind: 'mnemonic',
          kindBadge: 'Z/ARCH MNEMONIC',
          kindClass: 'is-asm',
          language: 'HLASM',
          path: '',
          line: 0,
          summary: HLASM_MNEMONICS[word],
        };
      }
    }

    // --- BMS & MFS contextual clauses (ATTRB, POS, unnamed DFHMDF) ---
    if (lang === 'BMS' || lang === 'MFS') {
      const attrM = /\bATTRB=(\([^)]*\)|[A-Za-z0-9]+)/i.exec(lineText);
      if (attrM && (word === 'ATTRB' || isOffsetWithinMatch(attrM, offset, ''))) {
        const dec = decodeBmsAttrb(attrM[1]);
        return {
          name: `ATTRB=${attrM[1].toUpperCase()}`,
          searchQuery: word,
          kind: 'bms_attrb',
          kindBadge: '3270 FIELD ATTRB',
          kindClass: 'is-screen',
          language: 'BMS',
          path: activePath,
          line: lineNo,
          summary: dec.summary,
          kvs: dec.decoded.map((d) => [d.flag, d.text]),
        };
      }
      if (lineInfo?.card && ['DFHMSD', 'DFHMDI', 'DFHMDF', 'POS', 'LENGTH', 'INITIAL', 'FMT', 'MSG', 'DEV', 'DIV', 'DFLD', 'MFLD'].includes(word)) {
        return lineInfo.card;
      }
    }

    // --- IMS DBD / PSB & CICS CSD contextual clauses ---
    if (lang === 'DBD' || lang === 'PSB') {
      const procM = /\bPROCOPT=([A-Za-z]+)/i.exec(lineText);
      if (procM && (word === 'PROCOPT' || word === procM[1].toUpperCase())) {
        const dec = decodeImsProcopt(procM[1]);
        if (dec) {
          return {
            name: `PROCOPT=${dec.code}`,
            searchQuery: `PROCOPT=${dec.code}`,
            kind: 'procopt',
            kindBadge: 'IMS PROCOPT',
            kindClass: 'is-asm',
            language: 'PSB',
            path: activePath,
            line: lineNo,
            summary: dec.summary,
            kvs: dec.items.map((it) => {
              const idx = it.indexOf(':');
              return [it.slice(0, idx), it.slice(idx + 1).trim()];
            }),
            risk: dec.risk,
          };
        }
      }
      if (lineInfo?.card && ['DBD', 'SEGM', 'FIELD', 'PCB', 'SENSEG', 'PSBGEN'].includes(word)) {
        return lineInfo.card;
      }
    }

    if (lang === 'CSD' && lineInfo?.card && ['DEFINE', 'ALTER', 'TRANSACTION', 'PROGRAM', 'FILE', 'MAPSET'].includes(word)) {
      return lineInfo.card;
    }

    // --- REXX directives (PARSE, EXECIO, ADDRESS TSO/ISPEXEC/MVS) ---
    if (lang === 'REXX') {
      if (word === 'EXECIO' || (/\bEXECIO\b/i.test(lineText) && ['DISKR', 'DISKW', 'DISKRU', 'FINIS', 'STEM'].includes(word))) {
        const modeM = /\b(DISKR|DISKW|DISKRU)\s+([A-Za-z0-9$@#_]+)/i.exec(lineText);
        const hasFinis = /\bFINIS\b/i.test(lineText);
        const modeDesc = {
          DISKR: 'DISKR — Reads lines sequentially from dataset DD',
          DISKW: 'DISKW — Writes lines sequentially to dataset DD',
          DISKRU: 'DISKRU — Reads lines for in-place update from dataset DD',
        };
        const dd = modeM ? modeM[2].toUpperCase() : '';
        return {
          name: 'EXECIO',
          searchQuery: dd || 'EXECIO',
          kind: 'rexx_directive',
          kindBadge: 'REXX I/O HOST CMD',
          kindClass: 'is-asm',
          language: 'REXX',
          sigBadge: modeM ? `${modeM[1].toUpperCase()} ${dd}` : 'DATASET I/O',
          path: activePath,
          line: lineNo,
          summary: `TSO/MVS REXX dataset I/O command${modeM ? `: ${modeDesc[modeM[1].toUpperCase()]} (${dd})` : ''}.${hasFinis ? ' FINIS closes the dataset after this operation.' : ' Note: without FINIS, the DD remains open at the current record pointer.'}`,
        };
      }
      if (word === 'PARSE' && /\bPARSE\b/i.test(lineText)) {
        return {
          name: 'PARSE',
          searchQuery: 'PARSE',
          kind: 'rexx_directive',
          kindBadge: 'REXX PARSE',
          kindClass: 'is-asm',
          language: 'REXX',
          path: activePath,
          line: lineNo,
          signature: lineText.trim(),
          summary: 'Splits and assigns strings into variables by whitespace, literal delimiters, or column positions (PARSE [UPPER] ARG | VAR | PULL | VALUE ... WITH).',
        };
      }
      const addrM = /\bADDRESS\s+['"]?(TSO|ISPEXEC|ISREDIT|MVS|SDSF|SYSCALL)['"]?/i.exec(lineText);
      if (addrM && (word === 'ADDRESS' || word === addrM[1].toUpperCase())) {
        const env = addrM[1].toUpperCase();
        const envDesc = {
          TSO: 'Routes host commands to TSO/E (ALLOCATE, FREE, LISTDS, SUBMIT, CALL).',
          ISPEXEC: 'Routes host commands to ISPF Dialog Manager (DISPLAY, TBOPEN, FTOPEN, LM* services).',
          ISREDIT: 'Routes macro commands to the ISPF Editor.',
          MVS: 'Routes commands directly to MVS native host environment (EXECIO, SUBCOM) without TSO TMP.',
          SDSF: 'Routes commands to System Display and Search Facility (JES spool & syslog automation).',
          SYSCALL: 'Routes commands to z/OS UNIX System Services REXX syscall interface.',
        };
        return {
          name: `ADDRESS ${env}`,
          searchQuery: `ADDRESS ${env}`,
          kind: 'rexx_directive',
          kindBadge: 'REXX HOST ENV',
          kindClass: 'is-asm',
          language: 'REXX',
          path: activePath,
          line: lineNo,
          summary: envDesc[env] || `Switches REXX host command environment to ${env}.`,
        };
      }
    }

    // --- Embedded EXEC CICS / EXEC SQL across COBOL, PL/I, HLASM ---
    if (['COBOL', 'PL/I', 'HLASM'].includes(lang)) {
      const cicsCmdM = /\bEXEC\s+CICS\s+([A-Za-z]+)/i.exec(lineText);
      if (cicsCmdM) {
        const cmd = cicsCmdM[1].toUpperCase();
        // Check resource target inside PROGRAM('X') / TRANSID('X') / MAPSET('X') / FILE('X')
        const resRe = /\b(PROGRAM|TRANSID|MAPSET|MAP|FILE)\s*\(\s*['"]?([A-Za-z0-9$@#_-]+)['"]?\s*\)/gi;
        let rm;
        while ((rm = resRe.exec(lineText)) !== null) {
          const rKind = rm[1].toUpperCase();
          const rVal = rm[2].toUpperCase();
          if (word === rVal) {
            const ws = resolveWorkspaceGraphEntity(rVal, activePath, 'TEXT');
            if (ws) return ws;
            return {
              name: rVal,
              searchQuery: rVal,
              kind: 'cics_target',
              kindBadge: `CICS ${rKind}`,
              kindClass: rKind === 'FILE' ? 'is-data' : (rKind === 'PROGRAM' ? 'is-proc' : 'is-screen'),
              language: 'CICS',
              path: activePath,
              line: lineNo,
              summary: `CICS ${rKind} '${rVal}' referenced by EXEC CICS ${cmd}.`,
            };
          }
        }
        if ((word === 'CICS' || word === cmd) && CICS_COMMANDS[cmd]) {
          return {
            name: `EXEC CICS ${cmd}`,
            searchQuery: `EXEC CICS ${cmd}`,
            kind: 'cics_cmd',
            kindBadge: 'CICS COMMAND',
            kindClass: 'is-screen',
            language: 'CICS',
            path: activePath,
            line: lineNo,
            signature: lineText.trim(),
            summary: CICS_COMMANDS[cmd],
          };
        }
      }
    }

    return null;
  }

  function resolveHoverForContext(ctx, pane, entry, mergedSymbolMap) {
    const lang = detectLanguage(pane.language, pane.path);
    const word = String(ctx.word || '').toUpperCase();
    const compound = String(ctx.compound || '').toUpperCase();
    if (!word && !compound) return null;

    // 1. Language-specific contextual clause / directive / mnemonic resolution
    const directiveHit = resolveContextualDirective(ctx, lang, pane.path, entry);
    if (directiveHit) return directiveHit;

    // 2. File & server symbol map lookup (compound first, then word, then stripped &:%)
    const syms = mergedSymbolMap || entry?.symbols || {};
    if (compound && syms[compound]) return syms[compound];
    if (word && !(lang === 'COBOL' && COBOL_KEYWORDS.has(word))) {
      if (syms[word]) return syms[word];
      const stripped = word.replace(/^[&%:]+|\.$/g, '');
      if (stripped && !(lang === 'COBOL' && COBOL_KEYWORDS.has(stripped)) && syms[stripped]) {
        return syms[stripped];
      }
    }

    // 3. Universal Workspace Graph Fallback across all languages
    if (compound && compound.includes('.')) {
      const wsComp = resolveWorkspaceGraphEntity(compound, pane.path, lang);
      if (wsComp) return wsComp;
    }
    if (word) {
      const isQuotedInLine = ctx.lineText && (ctx.lineText.includes(`'${word}'`) || ctx.lineText.includes(`"${word}"`));
      const wsWord = resolveWorkspaceGraphEntity(word, pane.path, isQuotedInLine ? 'TEXT' : lang);
      if (wsWord) return wsWord;
    }

    return null;
  }

  function resolveHoverForLine(lineText, tokenOrOffset, opts = {}) {
    const path = normalizePath(opts.path || '');
    const lines = Array.isArray(opts.lines) ? opts.lines : [lineText];
    const startLine = Number(opts.startLine) || 1;
    const lang = detectLanguage(opts.language || '', path);
    const lineNo = Number(opts.line) || startLine;
    const entry = extractClientSymbols(lines, path, startLine, lang, opts.analysis || null);
    let offset = 0;
    let word = '';
    if (typeof tokenOrOffset === 'number') {
      offset = tokenOrOffset;
      word = extractTokenAtOffset(lineText, offset);
    } else {
      const needle = String(tokenOrOffset || '');
      const idx = String(lineText || '').toUpperCase().indexOf(needle.toUpperCase());
      offset = idx >= 0 ? idx + 1 : 0;
      word = needle.toUpperCase();
    }
    const ctx = {
      word,
      compound: extractCompoundAtOffset(lineText, offset) || word,
      lineText,
      lineOffset: offset,
      lineNo,
    };
    return resolveHoverForContext(ctx, { path, language: lang, startLine }, entry, entry.symbols);
  }

  // ---------- Hover Card HTML Renderer ----------
  function renderCobolDataTooltipHtml(sym, activePath = '', symbolMap = null) {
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
    const splitBtn = isExternalCopy && originPath
      ? `<button type="button" class="zl-itip-btn" data-act="tip-split" data-path="${escAttr(originPath)}" data-line="${escAttr(String(sym.line || 1))}" title="Open defining file in split pane">Open in Split</button>`
      : '';
    const searchBtn = `<button type="button" class="zl-itip-btn" data-act="tip-search" data-query="${escAttr(sym.name)}" title="Search across all workspace code">Find in Code</button>`;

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
      + splitBtn
      + searchBtn
      + `</div>`
    );
  }

  function renderUniversalTooltipHtml(sym, activePath = '') {
    const defPath = normalizePath(sym.path || '');
    const normActive = normalizePath(activePath || '');
    const isOtherFile = Boolean(defPath && normActive && defPath !== normActive);
    const splitPath = normalizePath(sym.splitTargetPath || (isOtherFile ? defPath : ''));
    const splitLine = Number(sym.splitTargetLine || sym.line) || 1;
    const hasDef = Boolean((defPath && (sym.line > 0 || isOtherFile)) || (!defPath && sym.line > 0 && normActive));
    const gotoPath = defPath || normActive;
    const gotoLine = Number(sym.line) || 1;
    const searchQuery = String(sym.searchQuery || sym.name || '').trim();

    const kindBadge = sym.kindBadge || String(sym.kind || 'SYMBOL').replace(/_/g, ' ').toUpperCase();
    const kindCls = sym.kindClass ? ` ${escAttr(sym.kindClass)}` : '';
    const tierHtml = sym.tier && sym.tier.tier
      ? `<span class="zl-itip-tier is-${escAttr(sym.tier.tier)}" title="${escAttr(sym.tier.label || sym.tier.tier)}">${escHtml(sym.tier.label || sym.tier.tier.toUpperCase())}</span>`
      : '';
    const sigBadge = sym.sigBadge
      ? `<span class="zl-itip-pic">${escHtml(sym.sigBadge)}</span>`
      : '';
    const langPill = sym.language
      ? `<span class="zl-itip-sec">${escHtml(sym.language)}</span>`
      : '';

    let bodyHtml = '';
    if (sym.summary) {
      bodyHtml += `<div class="zl-itip-summary">${escHtml(sym.summary)}</div>`;
    }
    if (sym.signature) {
      bodyHtml += `<pre class="zl-itip-code">${escHtml(sym.signature)}</pre>`;
    }
    if (sym.risk) {
      bodyHtml += `<div class="zl-itip-risk">${escHtml(sym.risk)}</div>`;
    }
    if (Array.isArray(sym.metaChips) && sym.metaChips.length) {
      bodyHtml += `<div class="zl-itip-meta">${sym.metaChips.slice(0, 10).map((c) => `<span class="zl-itip-meta-chip">${escHtml(c)}</span>`).join('')}</div>`;
    }
    if (Array.isArray(sym.kvs) && sym.kvs.length) {
      const rows = sym.kvs.slice(0, 8).map(([k, v]) => (
        `<div class="zl-itip-kv"><span class="zl-itip-kv-k">${escHtml(k)}</span><span class="zl-itip-kv-v">${escHtml(v)}</span></div>`
      )).join('');
      bodyHtml += `<div class="zl-itip-kvs">${rows}</div>`;
    }
    if (Array.isArray(sym.children) && sym.children.length) {
      const maxKids = 12;
      const pills = sym.children.slice(0, maxKids).map((c) => `<span class="zl-itip-cond-pill">${escHtml(c)}</span>`).join('');
      const more = sym.children.length > maxKids
        ? `<span class="zl-itip-cond-pill">+${sym.children.length - maxKids} more</span>`
        : '';
      const lbl = sym.childrenLabel || `Members (${sym.children.length})`;
      bodyHtml += `<div class="zl-itip-conds-wrap"><div class="zl-itip-conds-lbl">${escHtml(lbl)}</div><div class="zl-itip-conds">${pills}${more}</div></div>`;
    }

    const originParts = [];
    if (defPath) originParts.push(defPath);
    if (sym.line > 0) {
      originParts.push(sym.endLine && sym.endLine > sym.line ? `L${sym.line}–L${sym.endLine}` : `L${sym.line}`);
    }
    if (originParts.length) {
      bodyHtml += `<div class="zl-itip-origin">${escHtml(originParts.join(' · '))}</div>`;
    }

    const btns = [];
    if (sym.openParaTree) {
      btns.push(`<button type="button" class="zl-itip-btn is-primary" data-act="tip-para-tree">Open Call Tree</button>`);
    }
    if (hasDef && gotoPath) {
      btns.push(`<button type="button" class="zl-itip-btn${!btns.length ? ' is-primary' : ''}" data-act="tip-goto" data-path="${escAttr(gotoPath)}" data-line="${escAttr(String(gotoLine))}" data-copybook="0">${isOtherFile ? 'Open Def' : 'Go to Def'}</button>`);
    }
    if (splitPath && (!normActive || splitPath !== normActive)) {
      btns.push(`<button type="button" class="zl-itip-btn" data-act="tip-split" data-path="${escAttr(splitPath)}" data-line="${escAttr(String(splitLine))}">Open in Split</button>`);
    }
    if (searchQuery) {
      btns.push(`<button type="button" class="zl-itip-btn" data-act="tip-search" data-query="${escAttr(searchQuery)}">Find in Code</button>`);
    }
    const gl = sym.graphLink;
    if (gl && typeof gl === 'object') {
      if (gl.type === 'lineage' && gl.store) {
        btns.push(`<button type="button" class="zl-itip-btn" data-act="tip-lineage" data-store="${escAttr(gl.store)}" data-store-kind="${escAttr(gl.storeKind || '')}">Lineage</button>`);
        if (gl.crudQuery) {
          btns.push(`<button type="button" class="zl-itip-btn" data-act="tip-crud" data-query="${escAttr(gl.crudQuery)}">CRUD</button>`);
        }
      } else if (gl.type === 'impact' && gl.target) {
        btns.push(`<button type="button" class="zl-itip-btn" data-act="tip-graph-impact" data-target="${escAttr(gl.target)}">Impact</button>`);
        if (gl.mapId) {
          btns.push(`<button type="button" class="zl-itip-btn" data-act="tip-map" data-map-id="${escAttr(gl.mapId)}">Show on Map</button>`);
        }
      } else if (gl.type === 'map' && gl.mapId) {
        if (gl.impactTarget) {
          btns.push(`<button type="button" class="zl-itip-btn" data-act="tip-graph-impact" data-target="${escAttr(gl.impactTarget)}">Impact</button>`);
        }
        btns.push(`<button type="button" class="zl-itip-btn" data-act="tip-map" data-map-id="${escAttr(gl.mapId)}">Show on Map</button>`);
      }
    }

    return (
      `<div class="zl-itip-hdr">`
      + `<span class="zl-itip-kind${kindCls}">${escHtml(kindBadge)}</span>`
      + `<span class="zl-itip-name">${escHtml(sym.name)}</span>`
      + sigBadge
      + tierHtml
      + langPill
      + `</div>`
      + `<div class="zl-itip-body">${bodyHtml}</div>`
      + (btns.length ? `<div class="zl-itip-foot">${btns.join('')}</div>` : '')
    );
  }

  function renderTooltipHtml(sym, activePath = '', symbolMap = null) {
    if (!sym) return '';
    if (sym.level !== undefined && sym.level !== null && String(sym.level) !== '' && (!sym.kind || sym.kind === 'data_item' || sym.kind === 'condition')) {
      return renderCobolDataTooltipHtml(sym, activePath, symbolMap);
    }
    return renderUniversalTooltipHtml(sym, activePath);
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
    const tipW = Math.min(448, vw - 24);
    const tipH = (elTip.offsetHeight && elTip.offsetHeight > 40) ? elTip.offsetHeight : 210;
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

  function showTooltipForSymbol(sym, activePath, anchorRect, symbolMap = null) {
    if (!ensureDom() || !elTip || !sym) return;
    clearHoverTimers();
    state.tipOpen = true;
    state.tipSymbol = sym;
    state.tipPath = normalizePath(activePath || sym.path || '');
    state.tipAnchorRect = anchorRect || { left: 24, top: 80, bottom: 100 };
    elTip.setAttribute('aria-label', `Source intelligence: ${sym.name || 'symbol'}`);
    elTip.innerHTML = renderTooltipHtml(sym, state.tipPath, symbolMap);
    elTip.hidden = false;
    positionTooltip(state.tipAnchorRect);
  }

  function hideTooltip() {
    clearHoverTimers();
    state.pendingHoverKey = '';
    if (!state.tipOpen && (!elTip || elTip.hidden)) return;
    state.tipOpen = false;
    state.tipSymbol = null;
    if (elTip) elTip.hidden = true;
  }

  function scheduleLeaveHide() {
    if (state.leaveTimer) clearTimeout(state.leaveTimer);
    state.leaveTimer = setTimeout(() => {
      state.leaveTimer = null;
      hideTooltip();
    }, HOVER_LEAVE_GRACE_MS);
  }

  function getCachedSymbolsForPane(pane) {
    ensureCacheFresh();
    const normPath = normalizePath(pane?.path || '');
    if (!normPath) return null;
    const cached = lruGet(state.symbolCache, normPath);
    if (cached) return cached;

    // 1. Inline COPY / INCLUDE peek block lines
    if (pane.isPeek) {
      let peekLines = null;
      let peekStart = pane.startLine || 1;
      let peekLang = pane.language || '';
      const cv = typeof window !== 'undefined' ? window.ZL_CODE_VIEWER : null;
      if (cv && typeof cv.getPeek === 'function' && pane.peekLine > 0) {
        const pData = cv.getPeek(pane.peekLine);
        if (pData && Array.isArray(pData.lines) && pData.lines.length) {
          peekLines = pData.lines;
          peekStart = pData.startLine || peekStart;
          peekLang = pData.language || peekLang;
        }
      }
      if (!peekLines && pane.peekEl && typeof pane.peekEl.querySelectorAll === 'function') {
        const domCodes = pane.peekEl.querySelectorAll('.zl-cv-code');
        if (domCodes && domCodes.length) {
          peekLines = [...domCodes].map((n) => String(n.textContent || ''));
        }
      }
      if (Array.isArray(peekLines) && peekLines.length) {
        const extracted = extractClientSymbols(peekLines, normPath, peekStart, peekLang);
        lruSet(state.symbolCache, normPath, extracted, MAX_SYMBOL_CACHE);
        return extracted;
      }
    }

    // 2. Primary or Split pane lines
    const vs = getViewerState();
    if (!vs) return null;
    const lines = pane.isSplit && vs.splitPath === normPath
      ? vs.splitLines
      : (vs.path === normPath ? vs.lines : null);
    const analysis = !pane.isSplit && vs.path === normPath ? vs.analysis : null;
    if (Array.isArray(lines) && lines.length) {
      const extracted = extractClientSymbols(lines, normPath, pane.startLine, pane.language, analysis);
      lruSet(state.symbolCache, normPath, extracted, MAX_SYMBOL_CACHE);
      return extracted;
    }
    return null;
  }

  function resolvePaneContext(target) {
    const vm = getViewerMeta();
    if (!vm || !vm.open) return null;

    // 1. Check inline COPY / INCLUDE peek card first
    const peekEl = target && typeof target.closest === 'function' ? target.closest('.zl-cv-peek') : null;
    if (peekEl) {
      const peekFor = Number(peekEl.dataset?.peekFor || peekEl.getAttribute?.('data-peek-for')) || 0;
      const rawPeekPath = peekEl.dataset?.peekPath || peekEl.getAttribute?.('data-peek-path') || '';
      const peekMember = peekEl.dataset?.peekMember || peekEl.getAttribute?.('data-peek-member') || `PEEK_${peekFor}`;
      const peekPath = normalizePath(rawPeekPath) || `peek/${peekMember}`;
      const peekLang = peekEl.dataset?.peekLang || peekEl.getAttribute?.('data-peek-lang') || vm.language || 'COBOL';
      const peekStart = Number(peekEl.dataset?.peekStart || peekEl.getAttribute?.('data-peek-start')) || 1;
      return {
        path: peekPath,
        realPath: normalizePath(rawPeekPath),
        language: detectLanguage(peekLang, peekPath),
        startLine: peekStart,
        isSplit: false,
        isPeek: true,
        peekLine: peekFor,
        peekEl,
        primaryPath: vm.path,
        primaryLanguage: detectLanguage(vm.language, vm.path),
        primaryStartLine: vm.startLine,
      };
    }

    // 2. Split pane (works for EVERY language!)
    const inSplit = Boolean(target && typeof target.closest === 'function' && target.closest('.zl-cv-split-viewport'));
    if (inSplit) {
      if (!vm.splitPath) return null;
      return {
        path: vm.splitPath,
        realPath: vm.splitPath,
        language: detectLanguage(vm.splitLanguage, vm.splitPath),
        startLine: vm.splitStartLine,
        isSplit: true,
        isPeek: false,
        primaryPath: vm.path,
        primaryLanguage: detectLanguage(vm.language, vm.path),
        primaryStartLine: vm.startLine,
      };
    }

    // 3. Primary pane (works for EVERY language!)
    if (!vm.path) return null;
    return {
      path: vm.path,
      realPath: vm.path,
      language: detectLanguage(vm.language, vm.path),
      startLine: vm.startLine,
      isSplit: false,
      isPeek: false,
      primaryPath: vm.path,
      primaryLanguage: detectLanguage(vm.language, vm.path),
      primaryStartLine: vm.startLine,
    };
  }

  function buildMergedSymbolMap(pane, cachedEntry, primaryEntry) {
    const shareAcrossPanes = (pane.isSplit || pane.isPeek)
      && primaryEntry?.symbols
      && pane.language === pane.primaryLanguage;
    if (!shareAcrossPanes) return cachedEntry?.symbols || {};
    return { ...primaryEntry.symbols, ...(cachedEntry?.symbols || {}) };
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

    const cachedEntry = getCachedSymbolsForPane(pane);
    const primaryEntry = (pane.isSplit || pane.isPeek) && pane.primaryPath && pane.primaryPath !== pane.path
      ? getCachedSymbolsForPane({
        path: pane.primaryPath,
        language: pane.primaryLanguage,
        startLine: pane.primaryStartLine,
        isSplit: false,
        isPeek: false,
      })
      : null;

    const symbolMap = buildMergedSymbolMap(pane, cachedEntry, primaryEntry);

    // Trigger background live load for ALL languages when server.sourceSymbols === true
    if (getServer()?.sourceSymbols === true && pane.realPath && (!cachedEntry || cachedEntry.source !== 'live')) {
      loadSymbolsForPath(pane.realPath, null, pane.startLine, pane.language);
    }

    const hoverCtx = extractHoverContextFromEvent(e, codeEl, symbolMap);
    const sym = resolveHoverForContext(hoverCtx, pane, cachedEntry, symbolMap);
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

    const activeFileForCard = pane.realPath || pane.primaryPath || pane.path;
    const hoverKey = `${pane.path}::${sym.name}::${hoverCtx.lineNo}`;
    const rect = typeof e.clientX === 'number' && typeof e.clientY === 'number'
      ? { left: e.clientX + 6, top: e.clientY - 6, bottom: e.clientY + 12 }
      : (typeof e.target.getBoundingClientRect === 'function'
        ? e.target.getBoundingClientRect()
        : { left: 40, top: 80, bottom: 100 });

    if (immediate) {
      showTooltipForSymbol(sym, activeFileForCard, rect, symbolMap);
      return;
    }

    if (state.tipOpen && state.tipSymbol && state.tipSymbol.name === sym.name && state.tipPath === normalizePath(activeFileForCard)) {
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
      const freshEntry = getCachedSymbolsForPane(pane);
      const freshMap = buildMergedSymbolMap(pane, freshEntry, primaryEntry);
      const freshSym = resolveHoverForContext(hoverCtx, pane, freshEntry, freshMap) || sym;
      showTooltipForSymbol(freshSym, activeFileForCard, rect, freshMap);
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
      const entry = getCachedSymbolsForPane(pane);
      const primaryEntry = (pane.isSplit || pane.isPeek) && pane.primaryPath && pane.primaryPath !== pane.path
        ? getCachedSymbolsForPane({
          path: pane.primaryPath,
          language: pane.primaryLanguage,
          startLine: pane.primaryStartLine,
          isSplit: false,
          isPeek: false,
        })
        : null;
      const syms = buildMergedSymbolMap(pane, entry, primaryEntry);
      const hoverCtx = extractHoverContextFromEvent(e, codeEl, syms);
      const resolved = resolveHoverForContext(hoverCtx, pane, entry, syms);
      if (resolved) {
        e.preventDefault?.();
        e.stopPropagation?.();
        if (e.shiftKey && pane.language === 'COBOL' && resolved.level) {
          hideTooltip();
          openDataFlow(resolved.name, { path: pane.realPath || pane.path, triggerEl: e.target });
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

    const incoming = new Set();
    for (const p of ordered) {
      for (const e of p.performs) {
        if (e.target !== p.name) incoming.add(e.target);
      }
      for (const caller of p.performedBy) {
        if (caller !== p.name) incoming.add(p.name);
      }
    }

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

    if (/\bEXEC\s+SQL\b/.test(t) || /:[A-Z][A-Z0-9-]*/.test(t)) {
      if (!/\b(?:INSERT|MERGE)\s+INTO\b/.test(t)) {
        const intoM = /\bINTO\b\s+([\s\S]*?)(?=\b(?:FROM|WHERE|GROUP|ORDER|HAVING|FOR|WITH|END-EXEC)\b|$)/.exec(t);
        if (intoM && /:[A-Z][A-Z0-9-]*/.test(intoM[1]) && findWordInText(intoM[1], matchedName) >= 0) {
          return { role: 'write', op: 'SQL INTO', sql: true };
        }
      }
      return { role: 'read', op: 'EXEC SQL', sql: true };
    }

    if (/\bCALL\b/.test(t) && /\bUSING\b/.test(t)) {
      const callM = /\bCALL\s+['"]?([A-Z0-9@#$_-]+)['"]?/.exec(t);
      return { role: 'pass', op: 'CALL USING', callTarget: callM ? callM[1] : '' };
    }

    if (/^\s*SET\b/.test(t)) {
      const toIdx = t.search(/\bTO\b/);
      if (toIdx < 0 || idx < toIdx) return { role: 'write', op: 'SET' };
      return { role: 'read', op: 'SET' };
    }

    if (/^\s*INITIALIZE\b/.test(t)) return { role: 'write', op: 'INITIALIZE' };
    if (/^\s*ACCEPT\b/.test(t)) return { role: 'write', op: 'ACCEPT' };

    if (/\bMOVE\b/.test(t)) {
      const toIdx = t.search(/\bTO\b/);
      if (toIdx >= 0 && idx > toIdx) return { role: 'write', op: 'MOVE' };
      return { role: 'read', op: 'MOVE' };
    }

    if (/\bCOMPUTE\b/.test(t)) {
      const eqIdx = t.indexOf('=');
      if (eqIdx >= 0 && idx < eqIdx) return { role: 'write', op: 'COMPUTE' };
      return { role: 'read', op: 'COMPUTE' };
    }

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

    if (/\b(UNSTRING|STRING)\b/.test(t)) {
      const verb = /\bUNSTRING\b/.test(t) ? 'UNSTRING' : 'STRING';
      const intoIdx = t.search(/\bINTO\b/);
      if (intoIdx >= 0 && idx > intoIdx) return { role: 'write', op: verb };
      return { role: 'read', op: verb };
    }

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
    const syms = symbolMap || extractClientSymbols(list, normPath, baseLine, 'COBOL').symbols;
    const rawDef = syms[fieldUp] || null;
    const def = rawDef && rawDef.level ? rawDef : null;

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
      if (s && s.level && s.redefines && s.redefines === fieldUp) relatedSet.add(s.name);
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

      const paraM = /^([A-Z0-9][A-Z0-9-]*)(?:\s+SECTION)?\.\s*$/.exec(up);
      if (paraM && !COBOL_KEYWORDS.has(paraM[1])) {
        curPara = paraM[1];
        continue;
      }

      let matched = '';
      for (const rn of relatedNames) {
        if (findWordInText(up, rn) >= 0) {
          matched = rn;
          break;
        }
      }
      if (!matched) continue;

      const is88Match = Boolean(syms[matched] && syms[matched].level && formatLevel(syms[matched].level) === '88');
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

      const tokens = up.match(/[A-Z][A-Z0-9-]*/g) || [];
      const peers = [];
      const peerSeen = new Set();
      for (const tok of tokens) {
        if (tok === fieldUp || tok === matched || peerSeen.has(tok) || COBOL_KEYWORDS.has(tok)) continue;
        if (syms[tok] && syms[tok].level) {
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

    const symEntry = getCachedSymbolsSync(normPath, lines, startLine, 'COBOL');
    const fallback = analyzeClientDataFlow(lines || [], fieldUp, normPath, symEntry?.symbols || null, startLine);
    lruSet(state.dataflowCache, key, fallback, MAX_DATAFLOW_CACHE);
    return fallback;
  }

  function populateFieldDatalist(path, lines, startLine) {
    if (!elDfDatalist) return;
    const entry = getCachedSymbolsSync(path, lines, startLine, 'COBOL');
    const names = entry && entry.symbols
      ? Object.keys(entry.symbols).filter((k) => Boolean(entry.symbols[k]?.level)).sort()
      : [];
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
      const entry = getCachedSymbolsSync(state.dfPath, vs?.lines || null, vs?.startLine || 1, 'COBOL');
      const topNames = entry && entry.symbols
        ? Object.keys(entry.symbols).filter((k) => entry.symbols[k]?.level && formatLevel(entry.symbols[k].level) !== '88').slice(0, 18)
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

    if (Array.isArray(data.boundaries) && data.boundaries.length) {
      const chips = data.boundaries.map((b, idx) => (
        `<button type="button" class="zl-df-bchip" data-act="df-boundary" data-bidx="${idx}" data-bkind="${escAttr(b.kind)}">${escHtml(b.label || b.target || b.kind)}</button>`
      )).join('');
      html += `<div class="zl-df-boundaries" data-role="df-boundaries">${chips}</div>`;
    }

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
      elTip.setAttribute('aria-label', 'Source symbol definition');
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
        } else if (act === 'tip-para-tree') {
          const p = state.tipPath || state.tipSymbol?.path || '';
          hideTooltip();
          openParaTree({ path: p, triggerEl: btn });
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
        } else if (act === 'tip-split') {
          const targetPath = normalizePath(btn.dataset?.path || btn.getAttribute?.('data-path') || '');
          const lineNo = Number(btn.dataset?.line || btn.getAttribute?.('data-line')) || 1;
          hideTooltip();
          if (targetPath && typeof window.ZL_CODE_VIEWER?.openSplit === 'function') {
            window.ZL_CODE_VIEWER.openSplit(targetPath, { line: lineNo });
          } else if (targetPath && typeof window.ZL_OPEN_CODE === 'function') {
            window.ZL_OPEN_CODE(targetPath, { line: lineNo });
          }
        } else if (act === 'tip-search') {
          const q = String(btn.dataset?.query || btn.getAttribute?.('data-query') || state.tipSymbol?.name || '').trim();
          hideTooltip();
          window.ZL_OPEN_CODE_SEARCH?.(q);
        } else if (act === 'tip-lineage') {
          const store = String(btn.dataset?.store || btn.getAttribute?.('data-store') || '').trim();
          const storeKind = String(btn.dataset?.storeKind || btn.getAttribute?.('data-store-kind') || '').trim();
          hideTooltip();
          window.ZL_OPEN_LINEAGE?.(store, storeKind || undefined);
        } else if (act === 'tip-crud') {
          const q = String(btn.dataset?.query || btn.getAttribute?.('data-query') || '').trim();
          hideTooltip();
          window.ZL_OPEN_CRUD?.(q);
        } else if (act === 'tip-graph-impact') {
          const tgt = String(btn.dataset?.target || btn.getAttribute?.('data-target') || '').trim();
          hideTooltip();
          window.ZL_OPEN_IMPACT?.(tgt);
        } else if (act === 'tip-map') {
          const mapId = String(btn.dataset?.mapId || btn.getAttribute?.('data-map-id') || '').trim();
          hideTooltip();
          if (mapId) {
            window.ZL_SHOW_VIEW?.('map');
            const fp = SC || (typeof window !== 'undefined' ? window.Floorplan : null);
            fp?.reveal?.(mapId);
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
    elPtModal.hidden = false;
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
    if (elPtModal) elPtModal.hidden = true;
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
    elDfModal.hidden = false;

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
    if (elDfModal) elDfModal.hidden = true;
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
    elFiModal.hidden = false;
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
    if (elFiModal) elFiModal.hidden = true;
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
    if (loadedPath) {
      if (getServer()?.sourceSymbols === true) {
        loadSymbolsForPath(loadedPath, null, vm?.startLine || 1, lang);
      } else {
        const vs = getViewerState();
        if (vs && vs.path === loadedPath && vs.lines.length) {
          getCachedSymbolsSync(loadedPath, vs.lines, vs.startLine, lang, vs.analysis);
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
    const publicApi = Object.freeze({
      openParaTree,
      openDataFlow,
      openFieldImpact,
      close,
      isOpen,
      handleKeydown,
      clearCache,
      lookupSymbol,
      _internal: Object.freeze({
        detectLanguage,
        extractClientSymbols,
        buildParagraphCallTree,
        filterParaNodes,
        analyzeClientDataFlow,
        renderTooltipHtml,
        extractTokenAtOffset,
        extractCompoundAtOffset,
        decodeJclDisp,
        decodeJclCond,
        decodeJclDsn,
        decodeHlasmStorageSpec,
        decodeBmsAttrb,
        decodeImsProcopt,
        resolveHoverForLine,
        resolveWorkspaceGraphEntity,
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
          tipKind: state.tipSymbol ? (state.tipSymbol.kind || (state.tipSymbol.level ? 'data_item' : '')) : '',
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
    window.ZL_COBOL_INTEL = publicApi;
    window.ZL_SOURCE_INTEL = publicApi;
  }
})();
