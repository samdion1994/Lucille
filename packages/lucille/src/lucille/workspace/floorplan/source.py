"""Safe, read-only source file viewer backend for ``lu floorplan serve``.

Reads a single repository file for ``GET /api/source`` with strict containment
inside the served repository root, denylisting internal/secret paths, rejecting
non-regular files (directories, FIFOs, sockets, devices), enforcing a raw size
cap, and performing EBCDIC-aware binary detection and decoding through
:mod:`lucille.core.source_io` and :func:`lucille.core.lines.split_source_lines`.
"""

from __future__ import annotations

import os
import re
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

from lucille.core.ai import SECRET_PATHS
from lucille.core.lines import split_source_lines
from lucille.core.paths import is_within_directory
from lucille.core.source_io import decode_source, detect_encoding

#: Hard cap on raw file size read from disk (5 MiB).
MAX_FILE_BYTES = 5 * 1024 * 1024
#: Maximum lines returned in a single ``/api/source`` response.
MAX_RESPONSE_LINES = 5000
#: Maximum total characters returned across ``lines`` in a single response.
MAX_RESPONSE_CHARS = 1_500_000
#: Maximum outline symbols returned for one file.
MAX_OUTLINE_ITEMS = 500
#: Maximum search matches returned by ``/api/source/search``.
MAX_SEARCH_MATCHES = 2000
#: Maximum query length accepted by ``/api/source/search``.
MAX_SEARCH_QUERY_CHARS = 500
#: Default wall-clock budget in seconds for ``/api/source/search``.
DEFAULT_SEARCH_TIMEOUT_S = 5.0
#: Prefix size examined for binary detection.
_BINARY_SAMPLE_BYTES = 64 * 1024
#: Maximum ratio of non-text control characters allowed in a decoded sample.
_MAX_CONTROL_RATIO = 0.02

_FORBIDDEN_DIRS = frozenset({".git", ".lucille"})
_FORBIDDEN_NAMES = frozenset(
    {
        ".env",
        ".envrc",
        ".netrc",
        ".npmrc",
        ".pypirc",
        ".pgpass",
        ".htpasswd",
        ".my.cnf",
        ".git-credentials",
        "credentials.json",
        ".credentials.json",
    }
)
_FORBIDDEN_PREFIXES = (".env.", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa")
_FORBIDDEN_SUFFIXES = (
    ".pem",
    ".key",
    ".p8",
    ".p12",
    ".pfx",
    ".jks",
    ".jceks",
    ".keystore",
    ".kdb",
    ".sth",
)

_EXT_LANG_KIND: dict[str, tuple[str, str]] = {
    ".cbl": ("COBOL", "program"),
    ".cob": ("COBOL", "program"),
    ".cobol": ("COBOL", "program"),
    ".cpy": ("COBOL", "copybook"),
    ".copy": ("COBOL", "copybook"),
    ".jcl": ("JCL", "job"),
    ".cntl": ("JCL", "job"),
    ".prc": ("JCL", "proc"),
    ".proc": ("JCL", "proc"),
    ".pli": ("PL/I", "program"),
    ".pl1": ("PL/I", "program"),
    ".inc": ("PL/I", "copybook"),
    ".asm": ("assembler", "program"),
    ".hlasm": ("assembler", "program"),
    ".mlc": ("assembler", "program"),
    ".mac": ("assembler", "copybook"),
    ".bms": ("definition", "bms"),
    ".csd": ("definition", "csd"),
    ".ddl": ("definition", "ddl"),
    ".sql": ("SQL", "ddl"),
    ".dbd": ("definition", "dbd"),
    ".psb": ("definition", "psb"),
    ".mfs": ("definition", "mfs"),
    ".rexx": ("REXX", "exec"),
    ".rex": ("REXX", "exec"),
    ".cut": ("COBOL", "test"),
}

# ---- outline patterns ----

_COBOL_DIV_RE = re.compile(
    r"^\s*(IDENTIFICATION|ID|ENVIRONMENT|DATA|PROCEDURE)\s+DIVISION\b",
    re.IGNORECASE,
)
_COBOL_SEC_RE = re.compile(
    r"^\s*([A-Z0-9][A-Z0-9-]*)\s+SECTION\s*\.",
    re.IGNORECASE,
)
_COBOL_FD_RE = re.compile(
    r"^\s*(FD|SD)\s+([A-Z0-9][A-Z0-9-]*)\b",
    re.IGNORECASE,
)
_COBOL_REC_RE = re.compile(
    r"^\s*01\s+([A-Z0-9][A-Z0-9-]*)\b",
    re.IGNORECASE,
)
_COBOL_PARA_RE = re.compile(
    r"^ {0,3}([A-Z0-9][A-Z0-9-]*)\s*\.\s*(?:\*>.*)?$",
    re.IGNORECASE,
)
_COBOL_NON_PARAS = frozenset(
    {
        "EXIT",
        "GOBACK",
        "CONTINUE",
        "ELSE",
        "END-IF",
        "END-PERFORM",
        "END-EVALUATE",
        "END-READ",
        "END-WRITE",
        "END-REWRITE",
        "END-DELETE",
        "END-CALL",
        "END-EXEC",
        "END-SEARCH",
        "END-STRING",
        "END-UNSTRING",
        "END-COMPUTE",
        "END-ADD",
        "END-SUBTRACT",
        "END-MULTIPLY",
        "END-DIVIDE",
        "EJECT",
        "SKIP1",
        "SKIP2",
        "SKIP3",
    }
)
_COBOL_FORMAT_DIR_RE = re.compile(
    r"^\s*>>\s*SOURCE\s+(?:FORMAT\s+(?:IS\s+)?)?(FREE|FIXED)\b",
    re.IGNORECASE,
)
_COBOL_FREE_LEAD_RE = re.compile(
    r"^ {0,5}(?:IDENTIFICATION|ID|ENVIRONMENT|DATA|PROCEDURE|PROGRAM-ID|"
    r"WORKING-STORAGE|LOCAL-STORAGE|LINKAGE|FILE|FD|SD|COPY|EXEC|"
    r"MOVE|PERFORM|IF|EVALUATE|CALL|DISPLAY|ACCEPT|RETURN|SEARCH|"
    r"STRING|UNSTRING|DELETE|DIVIDE|COMPUTE|ADD|SUBTRACT|MULTIPLY|"
    r"OPEN|CLOSE|READ|WRITE|REWRITE|GOBACK|STOP|EXIT|\*>|\d{2}\s)",
    re.IGNORECASE,
)
_COBOL_COL1_PARA_RE = re.compile(
    r"^[A-Z0-9][A-Z0-9-]*\.\s*(?:\*>.*)?$",
    re.IGNORECASE,
)

_JCL_STMT_RE = re.compile(
    r"^//([A-Z@#$][A-Z0-9@#$]{0,7})?\s+(JOB|PROC|EXEC)\b(.*)$",
    re.IGNORECASE,
)
_JCL_EXEC_TARGET_RE = re.compile(
    r"^\s*(?:(?:PGM|PROC)=)?([A-Z@#$][A-Z0-9@#$]{0,7})\b",
    re.IGNORECASE,
)
_PL1_PROC_RE = re.compile(
    r"^\s*([A-Z@#$][A-Z0-9@#$ _]{0,31}?)\s*:\s*(PROC|PROCEDURE|ENTRY)\b",
    re.IGNORECASE,
)
_ASM_STMT_RE = re.compile(
    r"^([A-Z@#$][A-Z0-9@#$]{0,62})?\s+(CSECT|DSECT|RSECT|START|ENTRY|MACRO)\b",
    re.IGNORECASE,
)
_ASM_PROTO_RE = re.compile(
    r"^(?:&[A-Z0-9@#$]+\s+)?([A-Z@#$][A-Z0-9@#$]{0,62})\b",
    re.IGNORECASE,
)
_BMS_RE = re.compile(
    r"^([A-Z@#$][A-Z0-9@#$]{0,7})\s+(DFHMSD|DFHMDI)\b",
    re.IGNORECASE,
)
_MFS_RE = re.compile(
    r"^([A-Z@#$][A-Z0-9@#$]{0,7})?\s+(FMT|MSG|DPAGE|LPAGE)\b",
    re.IGNORECASE,
)
_DDL_RE = re.compile(
    r"\bCREATE\s+(?:UNIQUE\s+)?(TABLE|VIEW|INDEX|DATABASE|TABLESPACE)\s+"
    r"([A-Z0-9_.\"#@$]+)",
    re.IGNORECASE,
)
_DBD_RE = re.compile(
    r"\b(DBD|SEGM|PCB|PSBGEN)\b(.*)$",
    re.IGNORECASE,
)
_IMS_NAME_RE = re.compile(
    r"\b(?:NAME|DBDNAME|PCBNAME|PSBNAME)\s*=\s*\(?([A-Z0-9@#$]+)",
    re.IGNORECASE,
)
_CSD_RE = re.compile(
    r"\bDEFINE\s+(TRANSACTION|PROGRAM|FILE|MAPSET|TDQUEUE|DB2ENTRY)\s*"
    r"\(\s*([^)\s]+)\s*\)",
    re.IGNORECASE,
)
_REXX_LABEL_RE = re.compile(r"^\s*([A-Z@#$][A-Z0-9@#$_.]{0,62})\s*:(?!=)", re.I)

# ---- lightweight analysis patterns ----

_COBOL_STR_RE = re.compile(r"'[^']*'|\"[^\"]*\"")
_COBOL_BRANCH_RE = re.compile(
    r"(?<![A-Z0-9-])"
    r"(?:IF|EVALUATE|WHEN|UNTIL|AT\s+END|INVALID\s+KEY|"
    r"ON\s+SIZE\s+ERROR|ON\s+OVERFLOW|ON\s+EXCEPTION)"
    r"(?![A-Z0-9-])",
    re.IGNORECASE,
)
_COBOL_PERFORM_RE = re.compile(
    r"(?<![A-Z0-9-])PERFORM\s+([A-Z0-9][A-Z0-9-]*)"
    r"(?:\s+(?:THRU|THROUGH)\s+([A-Z0-9][A-Z0-9-]*))?"
    r"(?:\s+(TIMES)(?![A-Z0-9-]))?",
    re.IGNORECASE,
)
_COBOL_PERFORM_SKIP = frozenset(
    {"UNTIL", "VARYING", "TIMES", "WITH", "TEST", "EXIT", "END-PERFORM"}
)
_COBOL_GOTO_RE = re.compile(
    r"(?<![A-Z0-9-])GO\s+TO\s+([A-Z0-9][A-Z0-9-]*)(?![A-Z0-9-])",
    re.IGNORECASE,
)
_COBOL_GOTO_SKIP = frozenset({"DEPENDING", "MORE-LABELS"})
_COBOL_GOTO_DEP_TAIL_RE = re.compile(
    r"^([A-Z0-9,\s-]+?)(?<![A-Z0-9-])DEPENDING(?![A-Z0-9-])",
    re.IGNORECASE,
)
_COBOL_GOTO_TOK_RE = re.compile(r"[A-Z0-9][A-Z0-9-]*", re.IGNORECASE)
_COBOL_GOTO_TAIL_STOP = _COBOL_NON_PARAS | frozenset(
    {
        "GO",
        "TO",
        "IF",
        "EVALUATE",
        "WHEN",
        "PERFORM",
        "MOVE",
        "CALL",
        "DISPLAY",
        "STOP",
        "READ",
        "WRITE",
        "OPEN",
        "CLOSE",
        "COMPUTE",
        "ADD",
        "SUBTRACT",
        "MULTIPLY",
        "DIVIDE",
        "SET",
        "EXEC",
        "MORE-LABELS",
    }
)
_COBOL_TERMINAL_RE = re.compile(
    r"(?<![A-Z0-9-])(?:GOBACK|STOP\s+RUN|EXIT\s+PROGRAM)(?![A-Z0-9-])",
    re.IGNORECASE,
)
_COBOL_COND_OPEN_RE = re.compile(
    r"(?<![A-Z0-9-])(?:IF|EVALUATE)(?![A-Z0-9-])",
    re.IGNORECASE,
)
_COBOL_COND_CLOSE_RE = re.compile(
    r"(?<![A-Z0-9-])(?:END-IF|END-EVALUATE)(?![A-Z0-9-])",
    re.IGNORECASE,
)
_COBOL_PERIOD_COND_RE = re.compile(
    r"(?<![A-Z0-9-])"
    r"(?:AT\s+END|INVALID\s+KEY|"
    r"ON\s+SIZE\s+ERROR|ON\s+OVERFLOW|ON\s+EXCEPTION)"
    r"(?![A-Z0-9-])",
    re.IGNORECASE,
)
_COBOL_PERIOD_END_RE = re.compile(r"\.(?:\s|$)")
_COBOL_SELECT_RE = re.compile(
    r"(?<![A-Z0-9-])SELECT\s+(?:OPTIONAL\s+)?([A-Z0-9][A-Z0-9-]*)(?![A-Z0-9-])",
    re.IGNORECASE,
)
_COBOL_ASSIGN_RE = re.compile(
    r"(?<![A-Z0-9-])ASSIGN\s+(?:TO\s+)?(?!TO(?![A-Z0-9-]))['\"]?"
    r"(?:UT-S-|DA-S-|DA-I-|AS-|UR-S-|S-)?([A-Z0-9@#$][A-Z0-9@#$-]*)['\"]?",
    re.IGNORECASE,
)
_COBOL_USING_RE = re.compile(r"(?<![A-Z0-9-])USING(?![A-Z0-9-])", re.IGNORECASE)
_COBOL_EXEC_START_RE = re.compile(
    r"(?<![A-Z0-9-])EXEC\s+(SQL|CICS)(?![A-Z0-9-])", re.IGNORECASE
)
_COBOL_END_EXEC_RE = re.compile(r"(?<![A-Z0-9-])END-EXEC(?![A-Z0-9-])", re.IGNORECASE)
_COBOL_CALL_SCAN_RE = re.compile(
    r"(?<![A-Z0-9-])CALL\s+"
    r"(?:['\"]([A-Z0-9@#$][A-Z0-9@#$_-]*)['\"]|([A-Z][A-Z0-9-]*)(?![A-Z0-9-]))"
    r"|'[^']*'|\"[^\"]*\"",
    re.IGNORECASE,
)
_COBOL_MQ_APIS = frozenset({"MQPUT", "MQGET", "MQOPEN", "MQPUT1"})
_COBOL_DYN_CALL_SKIP = frozenset(
    {
        "ON",
        "USING",
        "RETURNING",
        "BY",
        "CONTENT",
        "REFERENCE",
        "VALUE",
        "OVERFLOW",
        "EXCEPTION",
        "END-CALL",
    }
)
_CICS_LINK_XCTL_RE = re.compile(r"^\s*(LINK|XCTL)(?![A-Z0-9-])", re.IGNORECASE)
_CICS_PROGRAM_RE = re.compile(
    r"(?<![A-Z0-9-])PROGRAM\s*\(\s*['\"]([A-Z0-9@#$][A-Z0-9@#$_-]*)['\"]\s*\)",
    re.IGNORECASE,
)
_CICS_DYN_PROGRAM_RE = re.compile(
    r"(?<![A-Z0-9-])PROGRAM\s*\(\s*([A-Z][A-Z0-9-]*)\s*\)",
    re.IGNORECASE,
)
_CICS_QUEUE_RE = re.compile(
    r"^\s*(?:WRITEQ|READQ|DELETEQ)\s+(TS|TD)(?![A-Z0-9-])",
    re.IGNORECASE,
)
_CICS_QNAME_RE = re.compile(
    r"(?<![A-Z0-9-])QUEUE\s*\(\s*['\"]?([A-Z0-9@#$_-]+)['\"]?\s*\)",
    re.IGNORECASE,
)
_SQL_TBL = r'"?[A-Z@#$][A-Z0-9_@#$]*"?(?:\."?[A-Z@#$][A-Z0-9_@#$]*"?)?'
_SQL_INSERT_RE = re.compile(rf"^\s*INSERT\s+INTO\s+({_SQL_TBL})", re.IGNORECASE)
_SQL_UPDATE_RE = re.compile(rf"^\s*UPDATE\s+({_SQL_TBL})", re.IGNORECASE)
_SQL_DELETE_RE = re.compile(rf"^\s*DELETE\s+FROM\s+({_SQL_TBL})", re.IGNORECASE)
_SQL_SELECT_RE = re.compile(r"\bSELECT\b", re.IGNORECASE)
_SQL_FROM_RE = re.compile(rf"\b(?:FROM|JOIN)\s+({_SQL_TBL})", re.IGNORECASE)
_SQL_DYNAMIC_RE = re.compile(
    r"^\s*(?:EXECUTE\s+IMMEDIATE|PREPARE)\b",
    re.IGNORECASE,
)
_SQL_COMMENT_RE = re.compile(r"--[^\n]*")
_SQL_STR_RE = re.compile(r"'[^']*'")
_COBOL_FILE_OP_RE = re.compile(
    r"(?<![A-Z0-9-])(READ|WRITE|REWRITE|DELETE)\s+([A-Z0-9][A-Z0-9-]*)(?![A-Z0-9-])",
    re.IGNORECASE,
)
_COBOL_FILE_OP_SKIP = frozenset({"FROM", "INTO", "RECORD", "NEXT", "PREVIOUS", "END"})
_COBOL_OPEN_RE = re.compile(r"(?<![A-Z0-9-])OPEN(?![A-Z0-9-])(.*)$", re.IGNORECASE)
_COBOL_OPEN_TOK_RE = re.compile(r"[A-Z0-9][A-Z0-9-]*|\.", re.IGNORECASE)
_COBOL_OPEN_MODES = frozenset({"INPUT", "OUTPUT", "I-O", "EXTEND"})
_COBOL_OPEN_CLAUSES = frozenset({"WITH", "NO", "REWIND", "LOCK", "REVERSED"})
_COBOL_OPEN_STOP = frozenset(
    {
        "MOVE",
        "PERFORM",
        "IF",
        "ELSE",
        "END-IF",
        "READ",
        "WRITE",
        "REWRITE",
        "DELETE",
        "CLOSE",
        "CALL",
        "EXEC",
        "GOBACK",
        "EXIT",
        "STOP",
        "DISPLAY",
        "COMPUTE",
        "ADD",
        "SUBTRACT",
        "MULTIPLY",
        "DIVIDE",
        "EVALUATE",
        "SET",
        "INITIALIZE",
    }
)
_JCL_EXEC_PGM_RE = re.compile(
    r"^//([A-Z@#$][A-Z0-9@#$]{0,7})?\s+EXEC\b(.*)$",
    re.IGNORECASE,
)
_JCL_JOB_RE = re.compile(
    r"^//([A-Z@#$][A-Z0-9@#$]{0,7})?\s+JOB\b(.*)$",
    re.IGNORECASE,
)
_JCL_IF_RE = re.compile(
    r"^//([A-Z@#$][A-Z0-9@#$]{0,7})?\s+IF\b.*\bTHEN\b",
    re.IGNORECASE,
)
_JCL_COND_RE = re.compile(
    r"\bCOND=(\([^()]*(?:\([^()]*\)[^()]*)*\)|[A-Z]+)",
    re.IGNORECASE,
)
_JCL_SYM_PARAM_RE = re.compile(
    r"\b(?:DSN|DSNAME|PGM|PROC)=['\"]?([^,\s'\"]+)",
    re.IGNORECASE,
)
_JCL_SYM_TOKEN_RE = re.compile(r"(?<!&)&([A-Z][A-Z0-9#@$]{0,7})", re.IGNORECASE)
_JCL_CONTROL_CARD_UTILS = frozenset(
    {
        "IKJEFT01",
        "IKJEFT1A",
        "IKJEFT1B",
        "DFSORT",
        "SORT",
        "ICETOOL",
        "IDCAMS",
        "IEBGENER",
    }
)
_JCL_PGM_PARAM_RE = re.compile(
    r"\bPGM=([A-Z@#$][A-Z0-9@#$]{0,7})\b",
    re.IGNORECASE,
)
_JCL_PROC_PARAM_RE = re.compile(
    r"\bPROC=([A-Z@#$][A-Z0-9@#$]{0,7})\b",
    re.IGNORECASE,
)
_JCL_POS_PROC_RE = re.compile(
    r"^\s*([A-Z@#$][A-Z0-9@#$]{0,7})(?=[,\s]|$)",
    re.IGNORECASE,
)
_JCL_DD_RE = re.compile(
    r"^//(?:[A-Z@#$][A-Z0-9@#$]{0,7}\.)?([A-Z@#$][A-Z0-9@#$]{0,7})\s+DD\b(.*)$",
    re.IGNORECASE,
)
_JCL_ANON_DD_RE = re.compile(r"^//\s+DD\b", re.IGNORECASE)
_JCL_DSN_RE = re.compile(
    r"\b(?:DSN|DSNAME)=['\"]?([^,\s'\"]+)",
    re.IGNORECASE,
)
_JCL_DISP_RE = re.compile(
    r"\bDISP=(\([^)]*\)|[A-Z]+)",
    re.IGNORECASE,
)
_JCL_SKIP_DDS = frozenset({"SYSIN", "SYSOUT", "STEPLIB", "JOBLIB"})

# ---- COBOL data-item patterns ----

#: Maximum COBOL data-item symbols collected for one file + its copybooks.
MAX_DATA_SYMBOLS = 2000
_COBOL_COPY_KW_RE = re.compile(r"(?<![A-Z0-9-])COPY(?![A-Z0-9-])", re.IGNORECASE)
_COBOL_ITEM_START_RE = re.compile(
    r"^\s*(66|77|88|[1-4]\d|0?[1-9])(?=\s)(?:\s+([A-Z0-9][A-Z0-9-]*))?(.*)$",
    re.IGNORECASE,
)
_COBOL_ITEM_KEYWORDS = frozenset(
    {
        "FILLER",
        "PIC",
        "PICTURE",
        "USAGE",
        "VALUE",
        "VALUES",
        "REDEFINES",
        "OCCURS",
        "COMP",
        "COMP-1",
        "COMP-2",
        "COMP-3",
        "COMP-4",
        "COMP-5",
        "COMPUTATIONAL",
        "BINARY",
        "PACKED-DECIMAL",
        "DISPLAY",
        "INDEX",
        "POINTER",
        "RENAMES",
        "SIGN",
        "SYNC",
        "SYNCHRONIZED",
        "JUST",
        "JUSTIFIED",
        "BLANK",
        "EXTERNAL",
        "GLOBAL",
    }
)
_COBOL_PIC_RE = re.compile(
    r"(?<![A-Z0-9-])(?:PIC|PICTURE)(?:\s+IS)?\s+(\S+)",
    re.IGNORECASE,
)
_COBOL_USAGE_RE = re.compile(
    r"(?<![A-Z0-9-])(?:USAGE(?:\s+IS)?\s+)?"
    r"(COMP(?:-[1-5X])?|COMPUTATIONAL(?:-[1-5X])?|BINARY|PACKED-DECIMAL|"
    r"INDEX|POINTER|PROCEDURE-POINTER|FUNCTION-POINTER|DISPLAY(?:-1)?|NATIONAL)"
    r"(?![A-Z0-9-])",
    re.IGNORECASE,
)
_COBOL_REDEFINES_RE = re.compile(
    r"(?<![A-Z0-9-])REDEFINES\s+([A-Z0-9][A-Z0-9-]*)(?![A-Z0-9-])",
    re.IGNORECASE,
)
_COBOL_OCCURS_RE = re.compile(
    r"(?<![A-Z0-9-])OCCURS\s+(\d+(?:\s+TO\s+\d+)?)"
    r"(?:\s+TIMES)?(?:\s+DEPENDING\s+(?:ON\s+)?([A-Z0-9][A-Z0-9-]*))?",
    re.IGNORECASE,
)
_COBOL_VALUE_KW_RE = re.compile(
    r"(?<![A-Z0-9-])VALUES?(?:\s+(?:IS|ARE))?\s+",
    re.IGNORECASE,
)
_COBOL_VALUE_STOP_RE = re.compile(
    r"(?<![A-Z0-9-])(?:PIC|PICTURE|USAGE|OCCURS|REDEFINES|"
    r"COMP(?:-[1-5X])?|COMPUTATIONAL(?:-[1-5X])?|BINARY|PACKED-DECIMAL|"
    r"SYNCHRONIZED|SYNC|JUSTIFIED|JUST|BLANK|SIGN|GLOBAL|EXTERNAL|"
    r"INDEXED|ASCENDING|DESCENDING)(?![A-Z0-9-])",
    re.IGNORECASE,
)
_COBOL_COPY_RE = re.compile(
    r"(?<![A-Z0-9-])COPY\s+['\"]?([A-Z0-9@#$][A-Z0-9@#$_-]*)['\"]?",
    re.IGNORECASE,
)
_COBOL_SQL_INCLUDE_RE = re.compile(
    r"(?<![A-Z0-9-])INCLUDE\s+['\"]?([A-Z0-9@#$][A-Z0-9@#$_-]*)['\"]?",
    re.IGNORECASE,
)


class SourceError(Exception):
    """Structured error raised when a source file cannot be served."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "bad_request",
        status: int = 400,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.extra: dict[str, Any] = dict(extra or {})

    def payload(self) -> dict[str, Any]:
        """JSON error body returned to the client."""
        return {"error": self.message, "code": self.code, **self.extra}


class SourceNotModified(Exception):
    """Raised when ``If-None-Match`` matches the file's current ETag."""

    def __init__(self, etag: str) -> None:
        super().__init__(etag)
        self.etag = etag


@dataclass(frozen=True)
class _FileData:
    raw_bytes: bytes
    size_bytes: int
    mtime_ns: int
    etag: str


def _make_etag(mtime_ns: int, size_bytes: int, *, variant: str = "raw") -> str:
    return f'W/"{mtime_ns}-{size_bytes}-{variant}"'


def etag_matches(if_none_match: str | None, etag: str) -> bool:
    """True when HTTP ``If-None-Match`` matches *etag* (weak comparison)."""
    if not if_none_match:
        return False
    target = etag.removeprefix("W/").strip()
    for part in if_none_match.split(","):
        token = part.strip()
        if token == "*" or token.removeprefix("W/").strip() == target:
            return True
    return False


def normalize_source_path(raw: str) -> str:
    """Validate and canonicalize a repo-relative POSIX source path."""
    if not isinstance(raw, str) or not raw.strip():
        raise SourceError("path is required", code="bad_request", status=400)
    if "\x00" in raw or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        raise SourceError("invalid control character in path", code="bad_request")
    cleaned = raw.strip()
    if cleaned.startswith(("f:", "m:")):
        cleaned = cleaned[2:]
    cleaned = cleaned.replace("\\", "/")
    if not cleaned or cleaned.startswith("/") or ":" in cleaned:
        raise SourceError(
            "path must be relative to the repository", code="bad_request", status=400
        )
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned or cleaned.endswith("/"):
        raise SourceError("path must name a file", code="bad_request", status=400)
    parts = PurePosixPath(cleaned).parts
    if not parts or ".." in parts:
        raise SourceError("path traversal is not allowed", code="bad_request")
    canonical = "/".join(p for p in parts if p != ".")
    if not canonical:
        raise SourceError("path must name a file", code="bad_request", status=400)
    return canonical


def resolve_symbol_path(
    graph: dict[str, Any] | None, symbol: str, kind: str | None = None
) -> str:
    """Resolve a short symbol name (and optional kind) to a map file path."""
    sym = symbol.strip().upper()
    if not sym:
        raise SourceError("path or symbol is required", code="bad_request", status=400)
    kind_norm = (kind or "").strip().lower()
    seen: set[str] = set()
    matches: list[str] = []
    for entry in (graph or {}).get("files") or []:
        if not isinstance(entry, dict):
            continue
        p = entry.get("p")
        if not isinstance(p, str) or not p or p in seen:
            continue
        if kind_norm and str(entry.get("kind") or "").lower() != kind_norm:
            continue
        pure = PurePosixPath(p)
        names = {
            str(entry.get("name") or "").upper(),
            pure.stem.upper(),
            pure.name.upper(),
        }
        if sym in names:
            seen.add(p)
            matches.append(p)
    if not matches:
        raise SourceError(
            f"symbol {symbol.strip()!r} not found in map",
            code="not_found",
            status=404,
        )
    if len(matches) > 1:
        raise SourceError(
            f"symbol {symbol.strip()!r} matches multiple files",
            code="ambiguous",
            status=409,
            extra={"candidates": sorted(matches)},
        )
    return matches[0]


def _matches_secret_pattern(rel_lower: str, pattern: str) -> bool:
    pat = pattern.lower().lstrip("/")
    if pat.endswith("/**"):
        prefix = pat[:-3]
        return (
            rel_lower == prefix
            or rel_lower.startswith(prefix + "/")
            or f"/{prefix}/" in f"/{rel_lower}/"
        )
    return rel_lower == pat or rel_lower.endswith("/" + pat)


def is_forbidden_path(rel_posix: str) -> bool:
    """True when *rel_posix* names repo internals, credentials, or secrets."""
    parts = [p.lower() for p in PurePosixPath(rel_posix).parts]
    if not parts:
        return True
    if any(p in _FORBIDDEN_DIRS for p in parts):
        return True
    name = parts[-1]
    if (
        name in _FORBIDDEN_NAMES
        or name.startswith(_FORBIDDEN_PREFIXES)
        or name.endswith(_FORBIDDEN_SUFFIXES)
    ):
        return True
    rel_lower = "/".join(parts)
    return any(_matches_secret_pattern(rel_lower, pat) for pat in SECRET_PATHS)


def _is_excluded_dir(resolved: Path, exclude_dirs: tuple[Path, ...]) -> bool:
    for excluded in exclude_dirs:
        try:
            ex_root = excluded.resolve()
        except OSError:
            continue
        if resolved == ex_root or is_within_directory(resolved, ex_root):
            return True
    return False


def resolve_safe_path(
    repo: Path, raw_path: str, *, exclude_dirs: tuple[Path, ...] = ()
) -> tuple[str, Path]:
    """Normalize *raw_path*, check denylist/containment/exclusions, and resolve."""
    rel_posix = normalize_source_path(raw_path)
    if is_forbidden_path(rel_posix):
        raise SourceError(
            "access to this path is forbidden", code="forbidden", status=403
        )
    candidate = repo / PurePosixPath(rel_posix)
    try:
        repo_root = repo.resolve()
        resolved = candidate.resolve()
        resolved_rel = resolved.relative_to(repo_root).as_posix()
    except (OSError, RuntimeError, ValueError) as exc:
        raise SourceError(
            "path resolves outside the repository", code="forbidden", status=403
        ) from exc
    if not is_within_directory(resolved, repo_root):
        raise SourceError(
            "path resolves outside the repository", code="forbidden", status=403
        )
    if is_forbidden_path(resolved_rel) or _is_excluded_dir(resolved, exclude_dirs):
        raise SourceError(
            "access to this path is forbidden", code="forbidden", status=403
        )
    return rel_posix, resolved


def _stat_and_read(
    repo: Path, rel_posix: str, *, exclude_dirs: tuple[Path, ...] = ()
) -> _FileData:
    """Resolve *rel_posix* inside *repo*, verify containment/type/size, and read."""
    _, resolved = resolve_safe_path(repo, rel_posix, exclude_dirs=exclude_dirs)
    return _open_regular_bytes(resolved)


def _open_regular_bytes(resolved: Path) -> _FileData:
    try:
        st = os.stat(resolved)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise SourceError(
            "source file not found", code="not_found", status=404
        ) from exc
    except PermissionError as exc:
        raise SourceError("permission denied", code="forbidden", status=403) from exc
    except OSError as exc:
        raise SourceError(str(exc), code="not_found", status=404) from exc
    if stat.S_ISDIR(st.st_mode):
        raise SourceError(
            "path is a directory, not a source file", code="not_found", status=404
        )
    if not stat.S_ISREG(st.st_mode):
        raise SourceError("path is not a regular file", code="forbidden", status=403)
    if st.st_size > MAX_FILE_BYTES:
        raise SourceError(
            f"file exceeds {MAX_FILE_BYTES} bytes limit",
            code="too_large",
            status=413,
            extra={"sizeBytes": st.st_size, "maxBytes": MAX_FILE_BYTES},
        )
    return _read_fd_bounded(resolved)


def _read_fd_bounded(resolved: Path) -> _FileData:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    try:
        fd = os.open(resolved, flags)
    except FileNotFoundError as exc:
        raise SourceError(
            "source file not found", code="not_found", status=404
        ) from exc
    except PermissionError as exc:
        raise SourceError("permission denied", code="forbidden", status=403) from exc
    except OSError as exc:
        raise SourceError(str(exc), code="forbidden", status=403) from exc
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise SourceError(
                "path is not a regular file", code="forbidden", status=403
            )
        if fst.st_size > MAX_FILE_BYTES:
            raise SourceError(
                f"file exceeds {MAX_FILE_BYTES} bytes limit",
                code="too_large",
                status=413,
                extra={"sizeBytes": fst.st_size, "maxBytes": MAX_FILE_BYTES},
            )
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            data = fh.read(MAX_FILE_BYTES + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(data) > MAX_FILE_BYTES:
        raise SourceError(
            f"file exceeds {MAX_FILE_BYTES} bytes limit",
            code="too_large",
            status=413,
            extra={"sizeBytes": len(data), "maxBytes": MAX_FILE_BYTES},
        )
    return _FileData(
        raw_bytes=data,
        size_bytes=len(data),
        mtime_ns=fst.st_mtime_ns,
        etag=_make_etag(fst.st_mtime_ns, len(data)),
    )


def _detect_codec(raw: bytes) -> str:
    """Detect encoding with whole-file fallback matching ``source_io``."""
    detected = detect_encoding(raw)
    if detected not in ("utf-8", "ascii", "cp1252"):
        return detected
    try:
        raw.decode("utf-8" if detected == "ascii" else detected)
        return detected
    except UnicodeDecodeError:
        try:
            raw.decode("cp1252")
            return "cp1252"
        except UnicodeDecodeError:
            return "latin-1"


def _is_control_char(ch: str) -> bool:
    code = ord(ch)
    if code < 0x20:
        return ch not in "\t\n\r\f"
    return code == 0x7F or 0x80 <= code <= 0x9F


def _is_binary(raw: bytes, encoding: str) -> bool:
    """EBCDIC- and UTF-16-safe binary check."""
    if not raw:
        return False
    sample = raw[:_BINARY_SAMPLE_BYTES]
    if encoding != "utf-16" and b"\x00" in sample:
        return True
    decoded = decode_source(sample, encoding=encoding)
    if len(raw) > _BINARY_SAMPLE_BYTES and decoded:
        decoded = decoded[:-1]
    if not decoded:
        return False
    bad = sum(1 for ch in decoded if _is_control_char(ch))
    if encoding in ("utf-8", "utf-8-sig", "utf-16"):
        bad += decoded.count("\ufffd")
    return (bad / len(decoded)) > _MAX_CONTROL_RATIO


def file_metadata(
    rel_posix: str, graph: dict[str, Any] | None
) -> tuple[str, str, str, bool]:
    """Return ``(name, language, kind, in_map)`` from *graph* or extension."""
    files = (graph or {}).get("files") or []
    for entry in files:
        if isinstance(entry, dict) and entry.get("p") == rel_posix:
            stem = PurePosixPath(rel_posix).stem or PurePosixPath(rel_posix).name
            return (
                str(entry.get("name") or stem),
                str(entry.get("l") or "text"),
                str(entry.get("kind") or ""),
                True,
            )
    pure = PurePosixPath(rel_posix)
    lang, kind = _EXT_LANG_KIND.get(pure.suffix.lower(), ("text", "file"))
    return pure.stem or pure.name, lang, kind, False


def _slice_centered(
    all_lines: list[str], line: int
) -> tuple[list[str], int, int, bool, bool]:
    """Center a response window around 1-based *line* within line & char caps."""
    if line < 1:
        raise SourceError("line must be >= 1", code="bad_request", status=400)
    total = len(all_lines)
    if total == 0:
        return [], 0, 0, False, False
    c_idx = min(line, total) - 1
    rem_lines = MAX_RESPONSE_LINES - 1
    rem_chars = max(0, MAX_RESPONSE_CHARS - len(all_lines[c_idx]))
    up_lines = rem_lines // 2
    up_chars = rem_chars // 2
    lo = c_idx
    hi = c_idx
    while lo > 0 and (c_idx - lo) < up_lines:
        ln_len = len(all_lines[lo - 1])
        if ln_len > up_chars:
            break
        lo -= 1
        up_chars -= ln_len
        rem_chars -= ln_len
        rem_lines -= 1
    while hi + 1 < total and rem_lines > 0:
        ln_len = len(all_lines[hi + 1])
        if ln_len > rem_chars:
            break
        hi += 1
        rem_chars -= ln_len
        rem_lines -= 1
    while lo > 0 and rem_lines > 0:
        ln_len = len(all_lines[lo - 1])
        if ln_len > rem_chars:
            break
        lo -= 1
        rem_chars -= ln_len
        rem_lines -= 1
    chosen = all_lines[lo : hi + 1]
    start_line = lo + 1
    actual_end = hi + 1
    return chosen, start_line, actual_end, len(chosen) < total, actual_end < total


def _slice_lines(
    all_lines: list[str],
    start: int | None,
    end: int | None,
    line: int | None = None,
) -> tuple[list[str], int, int, bool, bool]:
    """Slice *all_lines* into ``(lines, start_line, end_line, truncated, has_more)``."""
    if line is not None and start is None and end is None:
        return _slice_centered(all_lines, line)
    total = len(all_lines)
    start_line = 1 if start is None else start
    if start_line < 1:
        raise SourceError("start must be >= 1", code="bad_request", status=400)
    if end is not None and end < start_line:
        raise SourceError("end must be >= start", code="bad_request", status=400)
    if total == 0:
        return [], 0, 0, False, False
    if start_line > total:
        return [], start_line, 0, True, False
    req_end = total if end is None else end
    window_end = min(req_end, total, start_line + MAX_RESPONSE_LINES - 1)
    chosen: list[str] = []
    chars = 0
    for text in all_lines[start_line - 1 : window_end]:
        if chosen and chars + len(text) > MAX_RESPONSE_CHARS:
            break
        chosen.append(text)
        chars += len(text)
    actual_end = start_line + len(chosen) - 1
    has_more = actual_end < total
    truncated = len(chosen) < total
    return chosen, start_line, actual_end, truncated, has_more


# ---- lightweight O(N) outline extraction ----


def _is_fixed_cobol_file(lines: list[str]) -> bool:
    """Detect whether a COBOL file uses fixed-format columns once per file."""
    fixed_hits = 0
    free_hits = 0
    checked = 0
    for line in lines:
        if not line.strip():
            continue
        m_dir = _COBOL_FORMAT_DIR_RE.match(line)
        if m_dir:
            return m_dir.group(1).upper() == "FIXED"
        if _COBOL_FREE_LEAD_RE.match(line) or _COBOL_COL1_PARA_RE.match(line):
            free_hits += 1
        elif len(line) > 6 and line[6] in " */-Dd":
            seq = line[:6].strip()
            if not seq or seq.isdigit():
                fixed_hits += 1
        checked += 1
        if checked >= 120:
            break
    return not (free_hits > 0 and free_hits >= fixed_hits)


def _cobol_code_area(line: str, *, fixed: bool = True) -> str | None:
    """Code text of a COBOL line (fixed or free format), or None for comments."""
    stripped = line.lstrip()
    if not stripped or stripped.startswith("*>"):
        return None
    if fixed:
        if len(line) > 6 and line[6] in "*/" and line[6:8] != "*>":
            return None
        return line[7:72].split("*>", 1)[0] if len(line) > 6 else None
    return line.split("*>", 1)[0]


def cobol_code_lines(lines: list[str]) -> list[tuple[int, str]]:
    """Return ``(1-based lineno, code)`` for non-comment COBOL lines."""
    fixed = _is_fixed_cobol_file(lines)
    out: list[tuple[int, str]] = []
    for lineno, raw in enumerate(lines, 1):
        code = _cobol_code_area(raw, fixed=fixed)
        if code and code.strip():
            out.append((lineno, code))
    return out


def _cobol_outline(lines: list[str], kind: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    section = "data" if kind == "copybook" else ""
    fixed = _is_fixed_cobol_file(lines)
    for lineno, raw in enumerate(lines, 1):
        if len(items) >= MAX_OUTLINE_ITEMS:
            break
        code = _cobol_code_area(raw, fixed=fixed)
        if not code or not code.strip():
            continue
        section = _cobol_outline_line(code, lineno, section, items)
    return items


def _cobol_outline_line(
    code: str, lineno: int, section: str, items: list[dict[str, Any]]
) -> str:
    m_div = _COBOL_DIV_RE.match(code)
    if m_div:
        div_name = m_div.group(1).upper()
        items.append(
            {"name": f"{div_name} DIVISION", "kind": "division", "line": lineno}
        )
        return (
            "proc"
            if div_name == "PROCEDURE"
            else ("data" if div_name == "DATA" else "")
        )
    m_sec = _COBOL_SEC_RE.match(code)
    if m_sec:
        items.append(
            {"name": f"{m_sec.group(1)} SECTION", "kind": "section", "line": lineno}
        )
        return section
    if section == "data":
        m_fd = _COBOL_FD_RE.match(code)
        if m_fd:
            items.append(
                {"name": m_fd.group(2), "kind": m_fd.group(1).lower(), "line": lineno}
            )
            return section
        m_rec = _COBOL_REC_RE.match(code)
        if m_rec and m_rec.group(1).upper() != "FILLER":
            items.append({"name": m_rec.group(1), "kind": "record", "line": lineno})
        return section
    if section == "proc":
        m_para = _COBOL_PARA_RE.match(code)
        if m_para and m_para.group(1).upper() not in _COBOL_NON_PARAS:
            items.append({"name": m_para.group(1), "kind": "paragraph", "line": lineno})
    return section


def _jcl_outline(lines: list[str]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for lineno, line in enumerate(lines, 1):
        if len(items) >= MAX_OUTLINE_ITEMS:
            break
        if not line.startswith("//") or line.startswith("//*"):
            continue
        m = _JCL_STMT_RE.match(line)
        if not m:
            continue
        label, op, rest = (m.group(1) or "").strip(), m.group(2).upper(), m.group(3)
        if op == "EXEC":
            target_m = _JCL_EXEC_TARGET_RE.search(rest)
            target = target_m.group(1) if target_m else ""
            name = label or target or f"STEP@{lineno}"
            items.append({"name": name, "kind": "step", "line": lineno})
        elif label:
            items.append({"name": label, "kind": op.lower(), "line": lineno})
    return items


def _pl1_outline(lines: list[str]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for lineno, line in enumerate(lines, 1):
        if len(items) >= MAX_OUTLINE_ITEMS:
            break
        m = _PL1_PROC_RE.match(line)
        if m:
            kind = "entry" if m.group(2).upper() == "ENTRY" else "procedure"
            items.append({"name": m.group(1).strip(), "kind": kind, "line": lineno})
    return items


def _asm_outline(lines: list[str]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    expect_proto = False
    for lineno, line in enumerate(lines, 1):
        if len(items) >= MAX_OUTLINE_ITEMS:
            break
        if not line or line.startswith("*") or line.startswith(".*"):
            continue
        if expect_proto:
            expect_proto = False
            pm = _ASM_PROTO_RE.match(line)
            if pm:
                items.append({"name": pm.group(1), "kind": "macro", "line": lineno})
            continue
        m = _ASM_STMT_RE.match(line)
        if not m:
            continue
        label, op = (m.group(1) or "").strip(), m.group(2).upper()
        if op == "MACRO":
            expect_proto = True
        elif label:
            items.append({"name": label, "kind": op.lower(), "line": lineno})
    return items


def _bms_mfs_outline(lines: list[str], kind: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    pattern = _MFS_RE if kind == "mfs" else _BMS_RE
    for lineno, line in enumerate(lines, 1):
        if len(items) >= MAX_OUTLINE_ITEMS:
            break
        if not line or line.startswith("*"):
            continue
        m = pattern.match(line)
        if not m:
            continue
        label, op = (m.group(1) or "").strip(), m.group(2).upper()
        sym_kind = (
            "mapset" if op == "DFHMSD" else ("map" if op == "DFHMDI" else op.lower())
        )
        items.append({"name": label or op, "kind": sym_kind, "line": lineno})
    return items


def _ddl_outline(lines: list[str]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for lineno, line in enumerate(lines, 1):
        if len(items) >= MAX_OUTLINE_ITEMS:
            break
        if line.lstrip().startswith("--"):
            continue
        m = _DDL_RE.search(line)
        if m:
            items.append(
                {
                    "name": m.group(2).rstrip("("),
                    "kind": m.group(1).lower(),
                    "line": lineno,
                }
            )
    return items


def _ims_def_outline(lines: list[str]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    kind_map = {"DBD": "dbd", "SEGM": "segment", "PCB": "pcb", "PSBGEN": "psb"}
    for lineno, line in enumerate(lines, 1):
        if len(items) >= MAX_OUTLINE_ITEMS:
            break
        if line.startswith("*"):
            continue
        m = _DBD_RE.search(line)
        if not m:
            continue
        op, rest = m.group(1).upper(), m.group(2)
        nm = _IMS_NAME_RE.search(rest)
        if nm:
            items.append({"name": nm.group(1), "kind": kind_map[op], "line": lineno})
    return items


def _csd_outline(lines: list[str]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for lineno, line in enumerate(lines, 1):
        if len(items) >= MAX_OUTLINE_ITEMS:
            break
        if line.lstrip().startswith("*"):
            continue
        m = _CSD_RE.search(line)
        if m:
            items.append(
                {"name": m.group(2), "kind": m.group(1).lower(), "line": lineno}
            )
    return items


def _rexx_outline(lines: list[str]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for lineno, line in enumerate(lines, 1):
        if len(items) >= MAX_OUTLINE_ITEMS:
            break
        m = _REXX_LABEL_RE.match(line)
        if m:
            items.append({"name": m.group(1), "kind": "label", "line": lineno})
    return items


def extract_outline(lines: list[str], language: str, kind: str) -> list[dict[str, Any]]:
    """Fast O(N) line-based symbol outline for *lines*; never raises on syntax issues."""
    lang = language.lower()
    k = kind.lower()
    if lang == "cobol":
        return _cobol_outline(lines, k)
    if lang == "jcl" or k in ("job", "proc", "member"):
        return _jcl_outline(lines)
    if lang in ("pl/i", "pl1"):
        return _pl1_outline(lines)
    if lang in ("assembler", "hlasm", "asm"):
        return _asm_outline(lines)
    if k in ("bms", "mfs"):
        return _bms_mfs_outline(lines, k)
    if k == "ddl" or lang == "sql":
        return _ddl_outline(lines)
    if k in ("dbd", "psb"):
        return _ims_def_outline(lines)
    if k == "csd":
        return _csd_outline(lines)
    if lang == "rexx":
        return _rexx_outline(lines)
    return []


# ---- lightweight O(N) source analysis ----


def _goto_depending_targets(cleaned: str, m: re.Match[str]) -> list[str] | None:
    tail_m = _COBOL_GOTO_DEP_TAIL_RE.match(cleaned[m.end() :])
    if not tail_m:
        return None
    extra = [tok.upper() for tok in _COBOL_GOTO_TOK_RE.findall(tail_m.group(1))]
    if any(tok in _COBOL_GOTO_TAIL_STOP for tok in extra):
        return None
    return extra


def _collect_cobol_gotos(
    cleaned: str, lineno: int, edges: list[tuple[int, dict[str, Any]]]
) -> None:
    for m in _COBOL_GOTO_RE.finditer(cleaned):
        first = m.group(1).upper()
        if first in _COBOL_GOTO_SKIP:
            continue
        targets = [first]
        dep_extra = _goto_depending_targets(cleaned, m)
        if dep_extra:
            targets.extend(dep_extra)
        for gt in targets:
            edges.append(
                (m.start(), {"target": gt, "thru": "", "line": lineno, "kind": "goto"})
            )


def _record_cobol_performs(
    cleaned: str,
    lineno: int,
    caller: str,
    callers_by_target: dict[str, list[dict[str, Any]]],
    para_performs: list[dict[str, Any]] | None = None,
) -> None:
    edges: list[tuple[int, dict[str, Any]]] = []
    for m in _COBOL_PERFORM_RE.finditer(cleaned):
        target, thru, inline_times = m.group(1), m.group(2), m.group(3)
        if inline_times and not thru:
            continue
        target_key = target.upper()
        if target_key in _COBOL_PERFORM_SKIP:
            continue
        callers_by_target.setdefault(target_key, []).append(
            {"name": caller, "line": lineno}
        )
        thru_key = _record_thru_caller(
            thru, target_key, caller, lineno, callers_by_target
        )
        if para_performs is not None:
            edges.append(
                (
                    m.start(),
                    {
                        "target": target_key,
                        "thru": thru_key,
                        "line": lineno,
                        "kind": "perform",
                    },
                )
            )
    if para_performs is not None:
        _collect_cobol_gotos(cleaned, lineno, edges)
        if edges:
            edges.sort(key=lambda item: item[0])
            para_performs.extend(edge for _, edge in edges)


def _record_thru_caller(
    thru: str | None,
    target_key: str,
    caller: str,
    lineno: int,
    callers_by_target: dict[str, list[dict[str, Any]]],
) -> str:
    if not thru:
        return ""
    thru_key = thru.upper()
    if thru_key in _COBOL_PERFORM_SKIP:
        return ""
    if thru_key != target_key:
        callers_by_target.setdefault(thru_key, []).append(
            {"name": caller, "line": lineno}
        )
    return thru_key


def _scan_cobol_select(
    code: str,
    lineno: int,
    pending_select: str | None,
    assigns: list[dict[str, Any]],
) -> str | None:
    m_sel = _COBOL_SELECT_RE.search(code)
    if m_sel:
        pending_select = m_sel.group(1)
    if pending_select is None:
        return None
    m_asgn = _COBOL_ASSIGN_RE.search(code)
    if m_asgn:
        assigns.append(
            {"dd": m_asgn.group(1).upper(), "fileName": pending_select, "line": lineno}
        )
        return None
    return None if "." in code else pending_select


@dataclass
class _CobolAnalysisState:
    section: str = ""
    pending_select: str | None = None
    pending_proc_using: bool = False
    linkage_line: int | None = None
    proc_line: int | None = None
    proc_using_line: int | None = None
    current_para: dict[str, Any] | None = None
    current_sec: str = ""
    para_period_cond: bool = False
    para_if_depth: int = 0
    para_terminal: list[bool] = field(default_factory=list)
    exec_kind: str = ""
    exec_start: int = 0
    exec_parts: list[str] = field(default_factory=list)
    paragraphs: list[dict[str, Any]] = field(default_factory=list)
    callers_by_target: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    assigns: list[dict[str, Any]] = field(default_factory=list)
    fds: list[dict[str, Any]] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)
    sql_ops: list[dict[str, Any]] = field(default_factory=list)
    file_ops: list[dict[str, Any]] = field(default_factory=list)
    dynamics: list[dict[str, Any]] = field(default_factory=list)


def _extract_sql_ops(
    sql_text: str,
    lineno: int,
    sql_ops: list[dict[str, Any]],
    dynamics: list[dict[str, Any]] | None = None,
) -> None:
    no_comments = _SQL_COMMENT_RE.sub(" ", sql_text)
    cleaned = _SQL_STR_RE.sub(" ", no_comments)
    if dynamics is not None and _SQL_DYNAMIC_RE.match(cleaned):
        dynamics.append(
            {
                "kind": "dynamic_sql",
                "target": "SQL",
                "line": lineno,
                "detail": "Dynamic SQL built at runtime",
            }
        )
    seen: set[tuple[str, str]] = set()

    def _add(raw_table: str, op: str) -> None:
        table = raw_table.replace('"', "").upper()
        key = (table, op)
        if key not in seen:
            seen.add(key)
            sql_ops.append({"table": table, "op": op, "line": lineno})

    for pattern, op in (
        (_SQL_INSERT_RE, "INSERT"),
        (_SQL_UPDATE_RE, "UPDATE"),
        (_SQL_DELETE_RE, "DELETE"),
    ):
        m = pattern.match(cleaned)
        if m:
            _add(m.group(1), op)
            break
    m_sel = _SQL_SELECT_RE.search(cleaned)
    if m_sel:
        for m_from in _SQL_FROM_RE.finditer(cleaned, m_sel.end()):
            _add(m_from.group(1), "SELECT")


def _extract_cics_calls(
    cics_text: str,
    lineno: int,
    calls: list[dict[str, Any]],
    dynamics: list[dict[str, Any]] | None = None,
) -> None:
    m_op = _CICS_LINK_XCTL_RE.match(cics_text)
    if m_op:
        m_pgm = _CICS_PROGRAM_RE.search(cics_text)
        if m_pgm:
            kind = "CICS_LINK" if m_op.group(1).upper() == "LINK" else "CICS_XCTL"
            calls.append(
                {"target": m_pgm.group(1).upper(), "kind": kind, "line": lineno}
            )
            return
        m_dyn = _CICS_DYN_PROGRAM_RE.search(cics_text)
        if m_dyn and dynamics is not None:
            dynamics.append(
                {
                    "kind": "dynamic_cics",
                    "target": m_dyn.group(1).upper(),
                    "line": lineno,
                    "detail": "Dynamic CICS transfer resolved at runtime",
                }
            )
        return
    m_q = _CICS_QUEUE_RE.match(cics_text)
    if m_q and dynamics is not None:
        m_qn = _CICS_QNAME_RE.search(cics_text)
        target = m_qn.group(1).upper() if m_qn else m_q.group(1).upper()
        dynamics.append(
            {
                "kind": "cics_queue",
                "target": target,
                "line": lineno,
                "detail": "CICS runtime queue (TSQ/TDQ)",
            }
        )


def _flush_cobol_exec(state: _CobolAnalysisState) -> None:
    if not state.exec_kind:
        return
    body = "\n".join(state.exec_parts)
    if state.exec_kind == "SQL":
        _extract_sql_ops(body, state.exec_start, state.sql_ops, state.dynamics)
    else:
        _extract_cics_calls(body, state.exec_start, state.calls, state.dynamics)
    state.exec_kind = ""
    state.exec_start = 0
    state.exec_parts = []


def _mask_cobol_strings(code: str) -> str:
    return _COBOL_STR_RE.sub(lambda m: " " * len(m.group(0)), code)


def _consume_cobol_exec(code: str, lineno: int, state: _CobolAnalysisState) -> str:
    masked = _mask_cobol_strings(code)
    if state.exec_kind:
        m_end = _COBOL_END_EXEC_RE.search(masked)
        if m_end:
            state.exec_parts.append(code[: m_end.start()])
            _flush_cobol_exec(state)
            return code[m_end.end() :]
        state.exec_parts.append(code)
        return ""
    m_start = _COBOL_EXEC_START_RE.search(masked)
    if m_start is None:
        return code
    if state.current_para is not None and state.para_terminal:
        state.para_terminal[-1] = False
    prefix = code[: m_start.start()]
    body = code[m_start.end() :]
    state.exec_kind = m_start.group(1).upper()
    state.exec_start = lineno
    m_end = _COBOL_END_EXEC_RE.search(masked, m_start.end())
    if m_end:
        state.exec_parts = [code[m_start.end() : m_end.start()]]
        _flush_cobol_exec(state)
        return f"{prefix} {code[m_end.end() :]}"
    state.exec_parts = [body]
    return prefix


def _record_cobol_calls(
    code: str,
    lineno: int,
    calls: list[dict[str, Any]],
    dynamics: list[dict[str, Any]],
) -> None:
    for m in _COBOL_CALL_SCAN_RE.finditer(code):
        if m.group(1):
            target = m.group(1).upper()
            calls.append({"target": target, "kind": "CALL", "line": lineno})
            if target in _COBOL_MQ_APIS:
                dynamics.append(
                    {
                        "kind": "mq",
                        "target": target,
                        "line": lineno,
                        "detail": "IBM MQ runtime messaging boundary",
                    }
                )
        elif m.group(2):
            target = m.group(2).upper()
            if target in _COBOL_DYN_CALL_SKIP:
                continue
            if target in _COBOL_MQ_APIS:
                dynamics.append(
                    {
                        "kind": "mq",
                        "target": target,
                        "line": lineno,
                        "detail": "IBM MQ runtime messaging boundary",
                    }
                )
            else:
                dynamics.append(
                    {
                        "kind": "dynamic_call",
                        "target": target,
                        "line": lineno,
                        "detail": "Dynamic CALL resolved at runtime",
                    }
                )


def _record_cobol_open_ops(
    cleaned: str, lineno: int, file_ops: list[dict[str, Any]]
) -> None:
    m_open = _COBOL_OPEN_RE.search(cleaned)
    if not m_open:
        return
    in_mode = False
    for m_tok in _COBOL_OPEN_TOK_RE.finditer(m_open.group(1)):
        tok = m_tok.group(0).upper()
        if tok == "." or tok in _COBOL_OPEN_STOP:
            break
        if tok in _COBOL_OPEN_MODES:
            in_mode = True
            continue
        if tok in _COBOL_OPEN_CLAUSES:
            continue
        if in_mode:
            file_ops.append({"fileName": tok, "op": "OPEN", "line": lineno})


def _record_cobol_file_ops(
    cleaned: str, lineno: int, file_ops: list[dict[str, Any]]
) -> None:
    for m in _COBOL_FILE_OP_RE.finditer(cleaned):
        fname = m.group(2).upper()
        if fname not in _COBOL_FILE_OP_SKIP:
            file_ops.append(
                {"fileName": fname, "op": m.group(1).upper(), "line": lineno}
            )
    _record_cobol_open_ops(cleaned, lineno, file_ops)


def _find_para_terminal(cleaned: str) -> re.Match[str] | None:
    term_m = _COBOL_TERMINAL_RE.search(cleaned)
    goto_m = _COBOL_GOTO_RE.search(cleaned)
    if goto_m and (
        goto_m.group(1).upper() in _COBOL_GOTO_SKIP
        or _goto_depending_targets(cleaned, goto_m) is not None
    ):
        goto_m = None
    candidates = [m for m in (term_m, goto_m) if m is not None]
    return max(candidates, key=lambda m: m.start()) if candidates else None


def _update_para_terminal(cleaned: str, state: _CobolAnalysisState) -> None:
    if not state.para_terminal:
        return
    best = _find_para_terminal(cleaned)
    if best is None:
        state.para_terminal[-1] = False
    else:
        prefix = cleaned[: best.start()]
        depth_at_best = max(
            0,
            state.para_if_depth
            + len(_COBOL_COND_OPEN_RE.findall(prefix))
            - len(_COBOL_COND_CLOSE_RE.findall(prefix)),
        )
        is_cond = (
            state.para_period_cond
            or depth_at_best > 0
            or bool(_COBOL_PERIOD_COND_RE.search(prefix))
        )
        state.para_terminal[-1] = not is_cond
    opens = len(_COBOL_COND_OPEN_RE.findall(cleaned))
    closes = len(_COBOL_COND_CLOSE_RE.findall(cleaned))
    state.para_if_depth = max(0, state.para_if_depth + opens - closes)
    if _COBOL_PERIOD_COND_RE.search(cleaned):
        state.para_period_cond = True
    if _COBOL_PERIOD_END_RE.search(cleaned):
        state.para_period_cond = False
        state.para_if_depth = 0


def _cobol_handle_division(
    m_div: re.Match[str], code: str, lineno: int, state: _CobolAnalysisState
) -> None:
    _flush_cobol_exec(state)
    div_name = m_div.group(1).upper()
    state.section = (
        "proc" if div_name == "PROCEDURE" else ("data" if div_name == "DATA" else "")
    )
    state.pending_select = None
    state.pending_proc_using = False
    state.current_para = None
    state.current_sec = ""
    state.para_period_cond = False
    state.para_if_depth = 0
    if div_name == "PROCEDURE":
        if state.proc_line is None:
            state.proc_line = lineno
        if _COBOL_USING_RE.search(code):
            if state.proc_using_line is None:
                state.proc_using_line = lineno
        elif "." not in code:
            state.pending_proc_using = True


def _cobol_handle_section(
    m_sec: re.Match[str], lineno: int, state: _CobolAnalysisState
) -> None:
    _flush_cobol_exec(state)
    sec_name = m_sec.group(1).upper()
    if state.section == "proc":
        state.current_sec = m_sec.group(1)
        state.current_para = None
        state.para_period_cond = False
        state.para_if_depth = 0
    elif sec_name == "LINKAGE" and state.linkage_line is None:
        state.linkage_line = lineno
    state.pending_select = None
    state.pending_proc_using = False


def _cobol_proc_line(code: str, lineno: int, state: _CobolAnalysisState) -> None:
    if state.pending_proc_using:
        if _COBOL_USING_RE.search(code):
            state.proc_using_line = lineno
            state.pending_proc_using = False
        elif "." in code:
            state.pending_proc_using = False
    if not state.exec_kind:
        m_para = _COBOL_PARA_RE.match(code)
        if m_para and m_para.group(1).upper() not in _COBOL_NON_PARAS:
            entry: dict[str, Any] = {
                "name": m_para.group(1),
                "line": lineno,
                "complexity": 1,
                "performedBy": [],
                "performs": [],
                "fallthrough": None,
            }
            state.paragraphs.append(entry)
            state.para_terminal.append(False)
            state.current_para = entry
            state.para_period_cond = False
            state.para_if_depth = 0
            state.pending_proc_using = False
            return
    rest = _consume_cobol_exec(code, lineno, state)
    if not rest.strip():
        return
    _record_cobol_calls(rest, lineno, state.calls, state.dynamics)
    cleaned = _COBOL_STR_RE.sub(" ", rest)
    para_performs: list[dict[str, Any]] | None = None
    if state.current_para is not None:
        state.current_para["complexity"] += len(_COBOL_BRANCH_RE.findall(cleaned))
        para_performs = state.current_para["performs"]
        _update_para_terminal(cleaned, state)
    caller = (
        str(state.current_para["name"])
        if state.current_para is not None
        else (state.current_sec or "PROCEDURE DIVISION")
    )
    _record_cobol_performs(
        cleaned, lineno, caller, state.callers_by_target, para_performs
    )
    _record_cobol_file_ops(cleaned, lineno, state.file_ops)


def _cobol_analysis(lines: list[str]) -> dict[str, Any]:
    fixed = _is_fixed_cobol_file(lines)
    state = _CobolAnalysisState()
    for lineno, raw in enumerate(lines, 1):
        code = _cobol_code_area(raw, fixed=fixed)
        if not code or not code.strip():
            continue
        m_div = _COBOL_DIV_RE.match(code)
        if m_div:
            _cobol_handle_division(m_div, code, lineno, state)
            continue
        m_sec = _COBOL_SEC_RE.match(code)
        if m_sec:
            _cobol_handle_section(m_sec, lineno, state)
            continue
        if state.section == "proc":
            _cobol_proc_line(code, lineno, state)
        elif state.section == "data":
            rest = _consume_cobol_exec(code, lineno, state)
            m_fd = _COBOL_FD_RE.match(rest)
            if m_fd and m_fd.group(1).upper() == "FD":
                state.fds.append({"fileName": m_fd.group(2).upper(), "line": lineno})
        else:
            state.pending_select = _scan_cobol_select(
                code, lineno, state.pending_select, state.assigns
            )
    _flush_cobol_exec(state)
    total_paras = len(state.paragraphs)
    for idx, para in enumerate(state.paragraphs):
        para["performedBy"] = state.callers_by_target.get(str(para["name"]).upper(), [])
        if idx + 1 < total_paras and not state.para_terminal[idx]:
            para["fallthrough"] = state.paragraphs[idx + 1]["name"]
    return {
        "paragraphs": state.paragraphs,
        "assigns": state.assigns,
        "linkageLine": state.linkage_line,
        "procLine": state.proc_line,
        "procUsingLine": state.proc_using_line,
        "fds": state.fds,
        "calls": state.calls,
        "sqlOps": state.sql_ops,
        "fileOps": state.file_ops,
        "dynamics": state.dynamics,
    }


def _jcl_disp_mode(disp: str) -> str:
    first = disp.strip("()").split(",", 1)[0].strip().upper()
    if first in ("NEW", "MOD"):
        return "write"
    if first == "OLD":
        return "both"
    return "read"


def _jcl_exec_targets(rest: str) -> tuple[str, str]:
    m_pgm = _JCL_PGM_PARAM_RE.search(rest)
    if m_pgm:
        return m_pgm.group(1).upper(), ""
    m_proc = _JCL_PROC_PARAM_RE.search(rest) or _JCL_POS_PROC_RE.match(rest)
    return "", (m_proc.group(1).upper() if m_proc else "")


def _jcl_update_dd(
    text: str,
    cur_dd: dict[str, Any],
    step: str,
    pgm: str,
    dds: list[dict[str, Any]],
) -> None:
    if not cur_dd["dsn"]:
        m_dsn = _JCL_DSN_RE.search(text)
        if m_dsn:
            cur_dd["dsn"] = m_dsn.group(1).upper()
            dds.append(
                {
                    "step": step,
                    "pgm": pgm,
                    "dd": cur_dd["dd"],
                    "dsn": cur_dd["dsn"],
                    "line": cur_dd["line"],
                }
            )
    if not cur_dd["disp"]:
        m_disp = _JCL_DISP_RE.search(text)
        if m_disp:
            cur_dd["disp"] = m_disp.group(1).upper()
            cur_dd["mode"] = _jcl_disp_mode(cur_dd["disp"])


def _jcl_record_symbolics(
    text: str, lineno: int, dynamics: list[dict[str, Any]]
) -> None:
    seen: set[str] = set()
    for m_param in _JCL_SYM_PARAM_RE.finditer(text):
        for m_sym in _JCL_SYM_TOKEN_RE.finditer(m_param.group(1)):
            sym = f"&{m_sym.group(1).upper()}"
            if sym not in seen:
                seen.add(sym)
                dynamics.append(
                    {
                        "kind": "jcl_symbolic",
                        "target": sym,
                        "line": lineno,
                        "detail": "JCL symbolic parameter substituted at submit time",
                    }
                )


def _jcl_record_cond(text: str, lineno: int, dynamics: list[dict[str, Any]]) -> None:
    m_cond = _JCL_COND_RE.search(text)
    if m_cond:
        dynamics.append(
            {
                "kind": "jcl_cond",
                "target": f"COND={m_cond.group(1).upper()}",
                "line": lineno,
                "detail": "Conditional JCL execution (COND=/IF)",
            }
        )


def _jcl_analysis(lines: list[str]) -> dict[str, Any]:
    dds: list[dict[str, Any]] = []
    steps: list[dict[str, Any]] = []
    dynamics: list[dict[str, Any]] = []
    current_step: dict[str, Any] | None = None
    step = ""
    pgm = ""
    pending_dd: dict[str, Any] | None = None
    in_job_or_exec = False
    for lineno, line in enumerate(lines, 1):
        if line.startswith("//*"):
            continue
        if not line.startswith("//"):
            pending_dd = None
            in_job_or_exec = False
            continue
        _jcl_record_symbolics(line, lineno, dynamics)
        m_if = _JCL_IF_RE.match(line)
        if m_if:
            pending_dd = None
            in_job_or_exec = False
            dynamics.append(
                {
                    "kind": "jcl_cond",
                    "target": (m_if.group(1) or "IF").upper(),
                    "line": lineno,
                    "detail": "Conditional JCL execution (COND=/IF)",
                }
            )
            continue
        m_job = _JCL_JOB_RE.match(line)
        if m_job:
            pending_dd = None
            in_job_or_exec = True
            _jcl_record_cond(m_job.group(2), lineno, dynamics)
            continue
        m_exec = _JCL_EXEC_PGM_RE.match(line)
        if m_exec:
            pending_dd = None
            in_job_or_exec = True
            step = (m_exec.group(1) or "").strip().upper()
            pgm, proc = _jcl_exec_targets(m_exec.group(2))
            current_step = {
                "step": step,
                "pgm": pgm,
                "proc": proc,
                "line": lineno,
                "dds": [],
            }
            steps.append(current_step)
            _jcl_record_cond(m_exec.group(2), lineno, dynamics)
            if pgm in _JCL_CONTROL_CARD_UTILS:
                dynamics.append(
                    {
                        "kind": "utility_control_card",
                        "target": pgm,
                        "line": lineno,
                        "detail": "Utility driven by SYSIN/SYSTSIN runtime control cards",
                    }
                )
            continue
        m_dd = _JCL_DD_RE.match(line)
        if m_dd:
            pending_dd = None
            in_job_or_exec = False
            dd_name = m_dd.group(1).upper()
            if dd_name in _JCL_SKIP_DDS:
                continue
            cur_dd: dict[str, Any] = {
                "dd": dd_name,
                "dsn": "",
                "disp": "",
                "mode": "read",
                "line": lineno,
            }
            _jcl_update_dd(m_dd.group(2), cur_dd, step, pgm, dds)
            if current_step is not None:
                current_step["dds"].append(cur_dd)
            pending_dd = cur_dd
            continue
        pending_dd, in_job_or_exec = _jcl_handle_continuation(
            line, lineno, pending_dd, in_job_or_exec, step, pgm, dds, dynamics
        )
    return {"dds": dds, "steps": steps, "dynamics": dynamics}


def _jcl_handle_continuation(
    line: str,
    lineno: int,
    pending_dd: dict[str, Any] | None,
    in_job_or_exec: bool,
    step: str,
    pgm: str,
    dds: list[dict[str, Any]],
    dynamics: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, bool]:
    is_cont = (
        line.startswith("// ")
        and not _JCL_STMT_RE.match(line)
        and not _JCL_ANON_DD_RE.match(line)
    )
    if not is_cont:
        return None, False
    if pending_dd is not None:
        _jcl_update_dd(line, pending_dd, step, pgm, dds)
    elif in_job_or_exec:
        _jcl_record_cond(line, lineno, dynamics)
    return pending_dd, in_job_or_exec


def extract_analysis(lines: list[str], language: str) -> dict[str, Any]:
    """Lightweight O(N) source analysis for ``/api/source``; never raises."""
    lang = language.lower()
    if lang == "cobol":
        return _cobol_analysis(lines)
    if lang == "jcl":
        return _jcl_analysis(lines)
    return {}


# ---- O(N) COBOL data-item symbol extraction ----


@dataclass
class _DataScanState:
    source_path: str
    from_copybook: bool
    in_data: bool
    section: str
    default_parent: str = ""
    in_exec_sql: bool = False
    stack: list[tuple[int, str]] = field(default_factory=list)
    last_field: dict[str, Any] | None = None
    pending_line: int = 0
    pending_level: str = ""
    pending_name: str = ""
    pending_parts: list[str] = field(default_factory=list)
    symbols: dict[str, dict[str, Any]] = field(default_factory=dict)
    copies: list[dict[str, Any]] = field(default_factory=list)


def _strip_stmt_period(text: str) -> str:
    masked = _mask_cobol_strings(text)
    m = _COBOL_PERIOD_END_RE.search(masked)
    return text[: m.start()] if m else text


def _extract_value_clause(raw_clauses: str) -> str:
    masked = _COBOL_STR_RE.sub(lambda m: "~" * len(m.group(0)), raw_clauses)
    m_val = _COBOL_VALUE_KW_RE.search(masked)
    if not m_val:
        return ""
    m_stop = _COBOL_VALUE_STOP_RE.search(masked, m_val.end())
    end = m_stop.start() if m_stop else len(raw_clauses)
    val = " ".join(raw_clauses[m_val.end() : end].split()).rstrip(".,;").strip()
    return val[:120]


def _parse_data_clauses(raw_clauses: str) -> tuple[str, str, str, str, str]:
    cleaned = _strip_stmt_period(raw_clauses)
    masked = _mask_cobol_strings(cleaned)
    m_pic = _COBOL_PIC_RE.search(masked)
    pic = m_pic.group(1).rstrip(",;").upper() if m_pic else ""
    m_usage = _COBOL_USAGE_RE.search(masked)
    usage = m_usage.group(1).upper() if m_usage else ""
    m_redef = _COBOL_REDEFINES_RE.search(masked)
    redefines = m_redef.group(1).upper() if m_redef else ""
    m_occ = _COBOL_OCCURS_RE.search(masked)
    occurs = ""
    if m_occ:
        occurs = " ".join(m_occ.group(1).upper().split())
        if m_occ.group(2):
            occurs = f"{occurs} DEPENDING ON {m_occ.group(2).upper()}"
    value = _extract_value_clause(cleaned)
    return pic, usage, value, redefines, occurs


def _nearest_named_parent(state: _DataScanState) -> str:
    for _lvl, nm in reversed(state.stack):
        if nm:
            return nm
    return state.default_parent


def _flush_pending_data_item(state: _DataScanState) -> None:
    if not state.pending_level:
        return
    lvl_int = int(state.pending_level)
    level_str = f"{lvl_int:02d}"
    name = state.pending_name
    start_line = state.pending_line
    raw_clauses = " ".join(state.pending_parts)
    state.pending_level = ""
    state.pending_name = ""
    state.pending_line = 0
    state.pending_parts = []
    pic, usage, value, redefines, occurs = _parse_data_clauses(raw_clauses)
    if lvl_int == 88:
        _store_88_item(state, name, value, start_line)
        return
    parent = _resolve_item_parent(state, lvl_int, name, is_group=not pic)
    if not name or len(state.symbols) >= MAX_DATA_SYMBOLS:
        state.last_field = None
        return
    entry: dict[str, Any] = {
        "name": name,
        "level": level_str,
        "pic": pic,
        "usage": usage,
        "value": value,
        "redefines": redefines,
        "occurs": occurs,
        "parent": parent,
        "parentPic": "",
        "section": state.section,
        "path": state.source_path,
        "line": start_line,
        "fromCopybook": state.from_copybook,
        "conditions": [],
    }
    state.symbols.setdefault(name, entry)
    state.last_field = entry


def _store_88_item(
    state: _DataScanState, name: str, value: str, start_line: int
) -> None:
    if not name or len(state.symbols) >= MAX_DATA_SYMBOLS:
        return
    parent_name = str(state.last_field["name"]) if state.last_field else ""
    parent_pic = str(state.last_field["pic"]) if state.last_field else ""
    if state.last_field is not None:
        state.last_field["conditions"].append(
            {"name": name, "value": value, "line": start_line}
        )
    state.symbols.setdefault(
        name,
        {
            "name": name,
            "level": "88",
            "pic": "",
            "usage": "",
            "value": value,
            "redefines": "",
            "occurs": "",
            "parent": parent_name,
            "parentPic": parent_pic,
            "section": state.section,
            "path": state.source_path,
            "line": start_line,
            "fromCopybook": state.from_copybook,
            "conditions": [],
        },
    )


def _resolve_item_parent(
    state: _DataScanState, lvl_int: int, name: str, *, is_group: bool
) -> str:
    if lvl_int == 66:
        return next((nm for _l, nm in state.stack if nm), "")
    if lvl_int == 77:
        state.stack.clear()
        return ""
    while state.stack and state.stack[-1][0] >= lvl_int:
        state.stack.pop()
    parent = "" if lvl_int == 1 else _nearest_named_parent(state)
    if is_group:
        state.stack.append((lvl_int, name))
    return parent


def _handle_data_exec_sql(code: str, lineno: int, state: _DataScanState) -> bool:
    masked = _mask_cobol_strings(code)
    has_start = bool(_COBOL_EXEC_START_RE.search(masked))
    if not state.in_exec_sql and not has_start:
        return False
    _flush_pending_data_item(state)
    m_inc = _COBOL_SQL_INCLUDE_RE.search(code)
    if m_inc:
        state.copies.append(
            {
                "member": m_inc.group(1).upper(),
                "line": lineno,
                "section": state.section,
                "parent": _nearest_named_parent(state),
                "kind": "INCLUDE",
            }
        )
    state.in_exec_sql = not bool(_COBOL_END_EXEC_RE.search(masked))
    return True


def _handle_data_item_line(code: str, lineno: int, state: _DataScanState) -> None:
    if _handle_data_exec_sql(code, lineno, state):
        return
    masked = _mask_cobol_strings(code)
    if _COBOL_COPY_KW_RE.search(masked):
        m_raw_copy = _COBOL_COPY_RE.search(code)
        if m_raw_copy:
            _flush_pending_data_item(state)
            state.copies.append(
                {
                    "member": m_raw_copy.group(1).upper(),
                    "line": lineno,
                    "section": state.section,
                    "parent": _nearest_named_parent(state),
                    "kind": "COPY",
                }
            )
            return
    if _COBOL_FD_RE.match(code):
        _flush_pending_data_item(state)
        state.stack.clear()
        state.last_field = None
        return
    m_item = _COBOL_ITEM_START_RE.match(code)
    if m_item:
        _flush_pending_data_item(state)
        raw_name = (m_item.group(2) or "").upper()
        rest = m_item.group(3) or ""
        if raw_name in _COBOL_ITEM_KEYWORDS:
            rest = f"{m_item.group(2)} {rest}"
            raw_name = ""
        state.pending_line = lineno
        state.pending_level = m_item.group(1)
        state.pending_name = raw_name
        state.pending_parts = [rest]
        if _COBOL_PERIOD_END_RE.search(_mask_cobol_strings(rest)):
            _flush_pending_data_item(state)
        return
    if state.pending_level:
        state.pending_parts.append(code)
        if _COBOL_PERIOD_END_RE.search(masked):
            _flush_pending_data_item(state)


def extract_cobol_data_items(
    lines: list[str],
    source_path: str,
    *,
    default_section: str = "",
    default_parent: str = "",
    assume_data: bool | None = None,
    from_copybook: bool = False,
) -> dict[str, Any]:
    """Extract COBOL DATA DIVISION items and COPY/INCLUDE directives in O(N)."""
    code_rows = cobol_code_lines(lines)
    if assume_data is None:
        has_div = any(_COBOL_DIV_RE.match(code) for _, code in code_rows)
        in_data = not has_div
    else:
        in_data = assume_data
    state = _DataScanState(
        source_path=source_path,
        from_copybook=from_copybook,
        in_data=in_data,
        section=default_section,
        default_parent=default_parent,
    )
    for lineno, code in code_rows:
        m_div = _COBOL_DIV_RE.match(code)
        if m_div:
            _flush_pending_data_item(state)
            div_name = m_div.group(1).upper()
            if div_name == "PROCEDURE":
                break
            state.in_data = div_name == "DATA"
            state.section = ""
            state.stack.clear()
            state.last_field = None
            continue
        if not state.in_data:
            continue
        m_sec = _COBOL_SEC_RE.match(code)
        if m_sec:
            _flush_pending_data_item(state)
            state.section = m_sec.group(1).upper()
            state.stack.clear()
            state.last_field = None
            continue
        _handle_data_item_line(code, lineno, state)
    _flush_pending_data_item(state)
    return {"symbols": state.symbols, "copies": state.copies}


def _safe_download_name(basename: str) -> str:
    cleaned = "".join(
        ch
        for ch in basename
        if 0x20 <= ord(ch) <= 0x7E and ch not in {'"', "\\", "/", ";"}
    ).strip()
    return cleaned or "source.txt"


def content_disposition_header(basename: str) -> str:
    """Build an ASCII-safe HTTP ``Content-Disposition`` attachment header.

    Restricts ``filename="..."`` to printable ASCII and appends RFC 5987
    ``filename*=UTF-8''...`` whenever *basename* contains non-ASCII characters.
    """
    ascii_name = _safe_download_name(basename)
    utf8_name = "".join(
        ch
        for ch in basename
        if ord(ch) >= 0x20 and not (0x7F <= ord(ch) <= 0x9F) and ch not in {"/", "\\"}
    ).strip()
    if any(ord(ch) > 0x7E for ch in utf8_name):
        encoded = quote(utf8_name, safe="!#$&+-.^_`|~", encoding="utf-8")
        return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"
    return f'attachment; filename="{ascii_name}"'


def _resolve_request_path(
    graph: dict[str, Any] | None,
    raw_path: str,
    symbol: str | None = None,
    kind: str | None = None,
) -> str:
    if isinstance(raw_path, str) and raw_path.strip():
        return normalize_source_path(raw_path)
    if symbol is not None and symbol.strip():
        return normalize_source_path(resolve_symbol_path(graph, symbol, kind=kind))
    return normalize_source_path(raw_path)


def _read_decoded(
    repo: Path,
    rel_posix: str,
    *,
    exclude_dirs: tuple[Path, ...] = (),
) -> tuple[str, str, _FileData]:
    """Read, verify non-binary, and decode to text."""
    fdata = _stat_and_read(repo, rel_posix, exclude_dirs=exclude_dirs)
    encoding = _detect_codec(fdata.raw_bytes)
    if _is_binary(fdata.raw_bytes, encoding):
        raise SourceError(
            "binary file cannot be displayed as source",
            code="binary_file",
            status=415,
        )
    text = decode_source(fdata.raw_bytes, encoding=encoding, source_label=rel_posix)
    return text, encoding, fdata


def read_source_lines(
    repo: Path,
    raw_path: str,
    *,
    exclude_dirs: tuple[Path, ...] = (),
) -> tuple[str, list[str], str]:
    """Read, validate, decode, and split *raw_path* into ``(rel_posix, lines, encoding)``."""
    rel_posix = normalize_source_path(raw_path)
    text, encoding, _fdata = _read_decoded(repo, rel_posix, exclude_dirs=exclude_dirs)
    return rel_posix, split_source_lines(text), encoding


def read_source_view(
    repo: Path,
    graph: dict[str, Any] | None,
    raw_path: str,
    *,
    symbol: str | None = None,
    kind: str | None = None,
    start: int | None = None,
    end: int | None = None,
    line: int | None = None,
    outline: bool = True,
    if_none_match: str | None = None,
    exclude_dirs: tuple[Path, ...] = (),
) -> dict[str, Any]:
    """Read and package one repository source file for ``GET /api/source``."""
    rel_posix = _resolve_request_path(graph, raw_path, symbol=symbol, kind=kind)
    text, encoding, fdata = _read_decoded(repo, rel_posix, exclude_dirs=exclude_dirs)
    all_lines = split_source_lines(text)
    sliced, start_line, end_line, truncated, has_more = _slice_lines(
        all_lines, start, end, line=line
    )
    view_etag = _make_etag(
        fdata.mtime_ns,
        fdata.size_bytes,
        variant=f"{start_line}-{end_line}-{int(outline)}",
    )
    if etag_matches(if_none_match, view_etag):
        raise SourceNotModified(view_etag)
    name, language, file_kind, in_map = file_metadata(rel_posix, graph)
    symbols = extract_outline(all_lines, language, file_kind) if outline else []
    analysis = extract_analysis(all_lines, language)
    return {
        "path": rel_posix,
        "name": name,
        "language": language,
        "kind": file_kind,
        "encoding": encoding,
        "sizeBytes": fdata.size_bytes,
        "mtimeMs": fdata.mtime_ns // 1_000_000,
        "etag": view_etag,
        "totalLines": len(all_lines),
        "startLine": start_line,
        "endLine": end_line,
        "truncated": truncated,
        "hasMore": has_more,
        "lines": sliced,
        "outline": symbols,
        "analysis": analysis,
        "inMap": in_map,
    }


def read_source_raw(
    repo: Path,
    graph: dict[str, Any] | None,
    raw_path: str,
    *,
    symbol: str | None = None,
    kind: str | None = None,
    exclude_dirs: tuple[Path, ...] = (),
) -> tuple[str, bytes, str]:
    """Read and decode a source file to UTF-8 bytes: ``(basename, data, etag)``."""
    rel_posix = _resolve_request_path(graph, raw_path, symbol=symbol, kind=kind)
    text, _encoding, fdata = _read_decoded(repo, rel_posix, exclude_dirs=exclude_dirs)
    return PurePosixPath(rel_posix).name, text.encode("utf-8"), fdata.etag


def compile_search_pattern(
    query: str, *, case_sensitive: bool, regex: bool
) -> re.Pattern[str]:
    """Validate *query* and compile a literal or regex search pattern."""
    if not isinstance(query, str) or query == "":
        raise SourceError("q is required", code="bad_request", status=400)
    if len(query) > MAX_SEARCH_QUERY_CHARS:
        raise SourceError(
            f"q exceeds {MAX_SEARCH_QUERY_CHARS} characters",
            code="bad_request",
            status=400,
        )
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        return re.compile(query if regex else re.escape(query), flags)
    except re.error as exc:
        raise SourceError(
            f"invalid regex: {exc}", code="bad_request", status=400
        ) from exc


def search_source(
    repo: Path,
    raw_path: str,
    query: str,
    *,
    case_sensitive: bool = False,
    regex: bool = False,
    exclude_dirs: tuple[Path, ...] = (),
    timeout_s: float = DEFAULT_SEARCH_TIMEOUT_S,
) -> dict[str, Any]:
    """Search all lines of a repository source file for ``GET /api/source/search``."""
    rel_posix = normalize_source_path(raw_path)
    pattern = compile_search_pattern(query, case_sensitive=case_sensitive, regex=regex)
    text, _encoding, _fdata = _read_decoded(repo, rel_posix, exclude_dirs=exclude_dirs)
    all_lines = split_source_lines(text)
    matches: list[dict[str, int]] = []
    truncated = False
    deadline = time.monotonic() + timeout_s
    for lineno, line_text in enumerate(all_lines, 1):
        pos = 0
        line_len = len(line_text)
        while pos <= line_len:
            if time.monotonic() >= deadline:
                truncated = True
                break
            m = pattern.search(line_text, pos)
            if m is None:
                break
            if len(matches) >= MAX_SEARCH_MATCHES:
                truncated = True
                break
            m_start, m_end = m.start(), m.end()
            matches.append({"line": lineno, "start": m_start, "end": m_end})
            pos = m_end if m_end > m_start else m_start + 1
        if truncated:
            break
    return {
        "path": rel_posix,
        "query": query,
        "caseSensitive": case_sensitive,
        "regex": regex,
        "matches": matches,
        "totalMatches": len(matches),
        "truncated": truncated,
    }
