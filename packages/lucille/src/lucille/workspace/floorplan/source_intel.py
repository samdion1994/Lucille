"""Multi-language mainframe source symbol extraction for ``GET /api/source/symbols``.

Extracts rich hover definitions across non-COBOL mainframe languages (JCL/PROC,
PL/I, HLASM, SQL/DB2 DDL, CICS BMS, IMS MFS, IMS DBD/PSB, CICS CSD, and REXX)
using fast, single-pass O(N) line scanners split exclusively via
:func:`lucille.core.lines.split_source_lines`.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from lucille.core.lines import split_source_lines
from lucille.workspace.floorplan import source

logger = logging.getLogger(__name__)

#: Hard cap on symbols returned for one file (matching ``source.MAX_DATA_SYMBOLS``).
MAX_DATA_SYMBOLS = 2000
#: Maximum included files merged at depth 1 (PL/I ``%INCLUDE``, HLASM ``COPY``).
MAX_INCLUDE_FILES = 8
#: Maximum child entries attached to a single composite symbol.
MAX_CHILDREN_PER_SYMBOL = 64

_EXT_TO_FAMILY: dict[str, str] = {
    ".jcl": "jcl",
    ".cntl": "jcl",
    ".prc": "jcl",
    ".proc": "jcl",
    ".pli": "pli",
    ".pl1": "pli",
    ".inc": "pli",
    ".incl": "pli",
    ".plinc": "pli",
    ".asm": "asm",
    ".hlasm": "asm",
    ".mlc": "asm",
    ".mac": "asm",
    ".maclib": "asm",
    ".alc": "asm",
    ".s": "asm",
    ".assemble": "asm",
    ".asmpgm": "asm",
    ".sql": "sql",
    ".ddl": "sql",
    ".bms": "bms",
    ".mfs": "mfs",
    ".dbd": "ims",
    ".psb": "ims",
    ".csd": "csd",
    ".rexx": "rexx",
    ".rex": "rexx",
}

_LANG_TO_FAMILY: dict[str, str] = {
    "jcl": "jcl",
    "proc": "jcl",
    "pl/i": "pli",
    "pl1": "pli",
    "pli": "pli",
    "hlasm": "asm",
    "assembler": "asm",
    "asm": "asm",
    "sql": "sql",
    "ddl": "sql",
    "db2": "sql",
    "bms": "bms",
    "mfs": "mfs",
    "dbd": "ims",
    "psb": "ims",
    "ims": "ims",
    "csd": "csd",
    "rexx": "rexx",
    "rex": "rexx",
}

_KIND_TO_FAMILY: dict[str, str] = {
    "job": "jcl",
    "proc": "jcl",
    "member": "jcl",
    "ddl": "sql",
    "bms": "bms",
    "mfs": "mfs",
    "dbd": "ims",
    "psb": "ims",
    "csd": "csd",
    "exec": "rexx",
}


@dataclass
class _IncludeContext:
    repo: Path | None = None
    rel_path: str = ""
    graph: dict[str, Any] | None = None
    exclude_dirs: tuple[Path, ...] = ()
    depth: int = 0


@dataclass
class _SymbolBag:
    source_path: str
    cap: int = MAX_DATA_SYMBOLS
    symbols: dict[str, dict[str, Any]] = field(default_factory=dict)
    included: list[str] = field(default_factory=list)
    truncated: bool = False

    def add(
        self,
        name: str,
        kind: str,
        line: int,
        *,
        end_line: int | None = None,
        signature: str = "",
        summary: str = "",
        attributes: dict[str, Any] | None = None,
        children: list[dict[str, Any]] | None = None,
        source_override: str | None = None,
        overwrite: bool = False,
    ) -> dict[str, Any] | None:
        key = name.strip().upper()
        if not key:
            return None
        existing = self.symbols.get(key)
        if existing is not None and not overwrite:
            return existing
        if existing is None and len(self.symbols) >= self.cap:
            self.truncated = True
            return None
        entry: dict[str, Any] = {
            "name": key,
            "kind": kind,
            "line": line,
            "endLine": end_line,
            "source": (
                self.source_path if source_override is None else source_override
            ),
            "signature": signature,
            "summary": summary,
            "attributes": dict(attributes or {}),
            "children": list(children or []),
        }
        self.symbols[key] = entry
        return entry


def _append_child(
    parent: dict[str, Any] | None,
    *,
    name: str,
    kind: str,
    line: int,
    signature: str,
    summary: str,
) -> None:
    if parent is None:
        return
    children = parent["children"]
    if len(children) < MAX_CHILDREN_PER_SYMBOL:
        children.append(
            {
                "name": name.strip().upper(),
                "kind": kind,
                "line": line,
                "signature": signature,
                "summary": summary,
            }
        )


def _classify_family(
    language: str, file_kind: str, rel_path: str, lines: list[str]
) -> str:
    lang_norm = language.strip().lower()
    kind_norm = file_kind.strip().lower()
    if lang_norm in _LANG_TO_FAMILY:
        return _LANG_TO_FAMILY[lang_norm]
    if kind_norm in _KIND_TO_FAMILY:
        return _KIND_TO_FAMILY[kind_norm]
    suffix = PurePosixPath(rel_path).suffix.lower() if rel_path else ""
    if suffix in _EXT_TO_FAMILY:
        return _EXT_TO_FAMILY[suffix]
    if lang_norm == "definition":
        return _sniff_definition_family(lines)
    return ""


def _sniff_definition_family(lines: list[str]) -> str:
    sample = "\n".join(lines[:60]).upper()
    if "DFHMSD" in sample or "DFHMDI" in sample or "DFHMDF" in sample:
        return "bms"
    if re.search(r"\b(?:DFLD|MFLD|FMTEND|MSGEND)\b", sample):
        return "mfs"
    if re.search(r"\b(?:DBD|SEGM|PSBGEN|SENSEG|PCB)\b", sample):
        return "ims"
    if re.search(r"\bDEFINE\s+(?:TRANSACTION|PROGRAM|FILE|MAPSET)\b", sample):
        return "csd"
    if re.search(r"\bCREATE\s+(?:UNIQUE\s+)?(?:TABLE|VIEW|ALIAS|INDEX)\b", sample):
        return "sql"
    return ""


def _split_top_level_commas(text: str) -> list[str]:
    """Split *text* on commas outside single/double quotes and parentheses."""
    parts: list[str] = []
    cur: list[str] = []
    depth = 0
    quote: str | None = None
    for ch in text:
        if quote is not None:
            cur.append(ch)
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
            cur.append(ch)
        elif ch == "(":
            depth += 1
            cur.append(ch)
        elif ch == ")":
            depth = max(0, depth - 1)
            cur.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(cur))
            cur.clear()
        else:
            cur.append(ch)
    if cur:
        parts.append("".join(cur))
    return parts


def _strip_first_unquoted_space(text: str) -> tuple[str, str]:
    """Split an HLASM/JCL operand field into ``(operands, trailing_remark)``."""
    depth = 0
    in_quote = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_quote:
            if ch == "'":
                if i + 1 < n and text[i + 1] == "'":
                    i += 2
                    continue
                in_quote = False
        elif ch == "'":
            in_quote = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch in (" ", "\t") and depth == 0:
            return text[:i], text[i:].strip()
        i += 1
    return text, ""


def _parse_macro_kwargs(operands: str) -> dict[str, str]:
    """Parse ``KEY=VAL,KEY2=(A,B),KEY3='X,Y'`` into uppercase key/value pairs."""
    out: dict[str, str] = {}
    for idx, token in enumerate(_split_top_level_commas(operands)):
        piece = token.strip()
        if not piece:
            continue
        if "=" in piece and not piece.startswith(("'", "(")):
            k, v = piece.split("=", 1)
            out[k.strip().upper()] = v.strip()
        elif idx == 0:
            out["_POS0"] = piece
    return out


def _unquote(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        inner = s[1:-1]
        return inner.replace("''", "'") if s[0] == "'" else inner
    return s


def _include_candidates(
    mem_up: str, suffixes: tuple[str, ...], ctx: _IncludeContext
) -> list[str]:
    candidates: list[str] = []
    for entry in (ctx.graph or {}).get("files") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("p"), str):
            continue
        raw_p = entry["p"]
        pure = PurePosixPath(raw_p)
        matches_name = (
            pure.stem.upper() == mem_up
            or str(entry.get("name") or "").upper() == mem_up
        )
        if matches_name and (not suffixes or pure.suffix.lower() in suffixes):
            candidates.append(raw_p)
    parent_dir = PurePosixPath(ctx.rel_path).parent if ctx.rel_path else PurePosixPath()
    search_dirs = (
        parent_dir,
        PurePosixPath("inc"),
        PurePosixPath("mac"),
        PurePosixPath(),
    )
    for base_dir in search_dirs:
        for ext in suffixes:
            for stem in (mem_up, mem_up.lower()):
                rel_cand = (base_dir / f"{stem}{ext}").as_posix().lstrip("./")
                if rel_cand and rel_cand not in candidates:
                    candidates.append(rel_cand)
    return candidates


def _resolve_include_lines(
    member: str,
    suffixes: tuple[str, ...],
    ctx: _IncludeContext,
) -> tuple[str, list[str]] | None:
    if ctx.repo is None or ctx.depth >= 1:
        return None
    mem_up = member.strip().upper()
    if not mem_up:
        return None
    for cand in _include_candidates(mem_up, suffixes, ctx):
        if cand != ctx.rel_path:
            loaded = _try_read_repo_lines(ctx.repo, cand, ctx.exclude_dirs)
            if loaded is not None:
                return loaded
    return None


def _try_read_repo_lines(
    repo: Path, cand: str, exclude_dirs: tuple[Path, ...]
) -> tuple[str, list[str]] | None:
    try:
        safe_rel, resolved = source.resolve_safe_path(
            repo, cand, exclude_dirs=exclude_dirs
        )
        if not resolved.is_file():
            return None
        safe_rel, inc_lines, _enc = source.read_source_lines(
            repo, safe_rel, exclude_dirs=exclude_dirs
        )
    except (source.SourceError, OSError):
        logger.debug("skipping include candidate %s", cand, exc_info=True)
        return None
    return safe_rel, inc_lines


# ============================================================================
# 1. JCL / PROC Extractor
# ============================================================================

_JCL_OPS = frozenset(
    {
        "JOB",
        "EXEC",
        "DD",
        "PROC",
        "PEND",
        "SET",
        "INCLUDE",
        "JCLLIB",
        "IF",
        "ELSE",
        "ENDIF",
        "OUTPUT",
        "COMMAND",
        "SCHEDULE",
        "EXPORT",
        "XMIT",
    }
)
_JCL_HEAD_RE = re.compile(
    r"^//([A-Z@#$][A-Z0-9@#$]{0,7}(?:\.[A-Z@#$][A-Z0-9@#$]{0,7})?)?\s+([A-Z]+)(?:\s+(.*))?$",
    re.IGNORECASE,
)
_JCL_SYM_REF_RE = re.compile(r"(?<!&)&([A-Z@#$][A-Z0-9@#$]{0,7})\b", re.IGNORECASE)
_JCL_UTILITY_NOTES: dict[str, str] = {
    "IEFBR14": "IBM no-op utility used to allocate, catalog, or delete datasets via DD DISP",
    "IDCAMS": "VSAM Access Method Services utility (DEFINE/DELETE/REPRO/ALTER via SYSIN)",
    "DFSORT": "IBM high-speed sort/merge/copy utility driven by SYSOUT/SYSIN control cards",
    "SORT": "z/OS sort/merge utility driven by SYSIN SORT/INCLUDE/OMIT control cards",
    "ICETOOL": "DFSORT multi-operation reporting and batch data utility",
    "IEBGENER": "Sequential dataset copy/reformat utility (SYSUT1 -> SYSUT2)",
    "IEBCOPY": "Partitioned dataset (PDS/PDSE) copy, compress, and unload utility",
    "IKJEFT01": "TSO/E batch terminal monitor program (often runs DB2 DSN RUN PROGRAM)",
    "IKJEFT1A": "TSO/E batch monitor program with enhanced return-code propagation",
    "IKJEFT1B": "TSO/E batch monitor program with full command abend/RC propagation",
    "DFHCSDUP": "CICS System Definition (CSD) offline batch maintenance utility",
    "DFSRRC00": "IMS region controller launching DLI/BMP/DBB application programs",
    "DSNTEP2": "DB2 batch dynamic SQL execution utility",
    "DSNTIAD": "DB2 batch dynamic SQL DDL/DML execution utility",
}
_DISP_STATUS_TEXT = {
    "SHR": "Shared read access to existing dataset",
    "OLD": "Exclusive access to existing dataset",
    "NEW": "Allocates new dataset",
    "MOD": "Appends to dataset (or allocates new if absent)",
}
_DISP_NORM_TEXT = {
    "CATLG": "catalogs on normal end",
    "KEEP": "keeps on normal end",
    "DELETE": "deletes on normal end",
    "PASS": "passes to subsequent step",
    "UNCATLG": "uncatalogs on normal end",
}
_DISP_ABEND_TEXT = {
    "DELETE": "deletes on abend",
    "KEEP": "keeps on abend",
    "CATLG": "catalogs on abend",
    "UNCATLG": "uncatalogs on abend",
}


@dataclass(frozen=True)
class _JclStmt:
    line: int
    end_line: int
    label: str
    op: str
    operands: str


def _trim_jcl_card(raw: str) -> str:
    if len(raw) == 80 and (raw[72:80].isdigit() or not raw[72:80].strip()):
        return raw[:72].rstrip()
    return raw.rstrip()


def _iter_jcl_statements(lines: list[str]) -> list[_JclStmt]:
    stmts: list[_JclStmt] = []
    cur: list[str] | None = None
    cur_meta: tuple[int, int, str, str] = (0, 0, "", "")
    instream = False
    for lineno, raw in enumerate(lines, 1):
        if instream:
            if raw.startswith("/*") or (
                raw.startswith("//") and not raw.startswith("//*")
            ):
                instream = False
            else:
                continue
        if raw.startswith("//*"):
            continue
        if not raw.startswith("//"):
            if cur is not None:
                stmts.append(_finish_jcl_stmt(cur_meta, cur))
                cur = None
            continue
        card = _trim_jcl_card(raw)
        if card == "//":
            if cur is not None:
                stmts.append(_finish_jcl_stmt(cur_meta, cur))
                cur = None
            continue
        cur, cur_meta, instream = _consume_jcl_card(card, lineno, cur, cur_meta, stmts)
    if cur is not None:
        stmts.append(_finish_jcl_stmt(cur_meta, cur))
    return stmts


def _finish_jcl_stmt(meta: tuple[int, int, str, str], parts: list[str]) -> _JclStmt:
    start_ln, end_ln, label, op = meta
    return _JclStmt(start_ln, end_ln, label, op, "".join(parts))


def _consume_jcl_card(
    card: str,
    lineno: int,
    cur: list[str] | None,
    cur_meta: tuple[int, int, str, str],
    stmts: list[_JclStmt],
) -> tuple[list[str] | None, tuple[int, int, str, str], bool]:
    m = _JCL_HEAD_RE.match(card)
    if cur is not None:
        if (
            cur[-1].endswith(",")
            and card.startswith("// ")
            and (m is None or m.group(2).upper() not in _JCL_OPS)
        ):
            cont_op, _remark = _strip_first_unquoted_space(card[2:].lstrip())
            cur.append(cont_op)
            cur_meta = (cur_meta[0], lineno, cur_meta[2], cur_meta[3])
            if cont_op.endswith(","):
                return cur, cur_meta, False
            stmts.append(_finish_jcl_stmt(cur_meta, cur))
            return None, cur_meta, False
        stmts.append(_finish_jcl_stmt(cur_meta, cur))
        cur = None
    if m is None:
        return None, cur_meta, False
    label = (m.group(1) or "").strip().upper()
    op = m.group(2).upper()
    if op not in _JCL_OPS:
        return None, cur_meta, False
    ops_part, _rem = _strip_first_unquoted_space((m.group(3) or "").lstrip())
    is_instream = op == "DD" and ops_part.upper() in ("*", "DATA")
    if ops_part.endswith(","):
        return [ops_part], (lineno, lineno, label, op), is_instream
    stmts.append(_JclStmt(lineno, lineno, label, op, ops_part))
    return None, cur_meta, is_instream


def _explain_jcl_disp(
    disp: str, sysout: str, is_dummy: bool, is_instream: bool
) -> tuple[str, str]:
    if sysout:
        return f"Spool output stream (SYSOUT={sysout})", "write"
    if is_dummy:
        return "Dummy / discarded dataset I/O (DUMMY / NULLFILE)", "none"
    if is_instream:
        return "In-stream control cards / inline data (DD *)", "read"
    if not disp:
        return "Default NEW,DELETE allocation", "write"
    parts = [p.strip().upper() for p in disp.strip("()").split(",")]
    status = parts[0] if parts and parts[0] else "NEW"
    default_end = "DELETE" if status == "NEW" else "KEEP"
    normal = parts[1] if len(parts) > 1 and parts[1] else default_end
    abend = parts[2] if len(parts) > 2 and parts[2] else normal
    if status == "MOD" and normal == "DELETE":
        return (
            f"Pre-delete / scratch pattern (DISP={disp}): touches dataset and deletes it",
            "delete",
        )
    st_txt = _DISP_STATUS_TEXT.get(status, f"Status {status}")
    nm_txt = _DISP_NORM_TEXT.get(normal, f"normal={normal}")
    ab_txt = _DISP_ABEND_TEXT.get(abend, f"abend={abend}")
    mode = (
        "write" if status in ("NEW", "MOD") else ("both" if status == "OLD" else "read")
    )
    if normal == abend and normal == "KEEP":
        return f"{st_txt}; kept on normal or abnormal end (DISP={disp})", mode
    return f"{st_txt}; {nm_txt}, {ab_txt} (DISP={disp})", mode


def _add_jcl_symbolic(
    bag: _SymbolBag,
    sym_name: str,
    val: str,
    line: int,
    origin: str,
    *,
    overwrite: bool,
) -> None:
    clean = sym_name.lstrip("&").strip().upper()
    if not clean:
        return
    amp = f"&{clean}"
    sig = f"{amp}={val}" if val or origin != "reference" else amp
    if origin == "PROC":
        summary = f"JCL PROC symbolic parameter {amp} (default: {val if val != '' else '(empty)'})."
    elif origin == "SET":
        summary = f"JCL SET symbolic parameter {amp} = {val}."
    else:
        summary = f"JCL symbolic parameter {amp} substituted at submit/expansion time."
    attrs: dict[str, Any] = {
        "symbol": amp,
        "value": val,
        "default": val if origin == "PROC" else "",
        "origin": origin,
    }
    for key in (clean, amp):
        prev = bag.symbols.get(key)
        should_ow = overwrite or (
            prev is not None
            and prev.get("kind") == "jcl_symbolic"
            and prev.get("attributes", {}).get("origin") == "reference"
        )
        bag.add(
            key,
            "jcl_symbolic",
            line,
            signature=sig,
            summary=summary,
            attributes=attrs,
            overwrite=should_ow,
        )


def _handle_jcl_proc_or_set(stmt: _JclStmt, bag: _SymbolBag) -> None:
    if stmt.op == "PROC" and stmt.label:
        sig = f"//{stmt.label} PROC {stmt.operands}".strip()
        bag.add(
            stmt.label,
            "jcl_proc",
            stmt.line,
            end_line=stmt.end_line if stmt.end_line > stmt.line else None,
            signature=sig,
            summary=f"JCL procedure header {stmt.label}.",
            attributes={"header": True},
            overwrite=True,
        )
    kw = _parse_macro_kwargs(stmt.operands)
    for k, raw_v in kw.items():
        if k == "_POS0":
            continue
        _add_jcl_symbolic(
            bag,
            k,
            _unquote(raw_v),
            stmt.line,
            stmt.op,
            overwrite=(stmt.op == "SET"),
        )


def _handle_jcl_exec(
    stmt: _JclStmt, bag: _SymbolBag
) -> tuple[str, dict[str, Any] | None]:
    kw = _parse_macro_kwargs(stmt.operands)
    pgm = _unquote(kw.get("PGM", "")).upper()
    proc = _unquote(kw.get("PROC", "") or ("" if pgm else kw.get("_POS0", ""))).upper()
    cond = kw.get("COND", "")
    parm = _unquote(kw.get("PARM", ""))
    step_name = stmt.label
    target_desc = f"PGM={pgm}" if pgm else f"PROC={proc}"
    sig = f"//{step_name} EXEC {target_desc}" + (f",COND={cond}" if cond else "")
    util_note = _JCL_UTILITY_NOTES.get(pgm, "")
    cond_suffix = f"; guarded by COND={cond}" if cond else ""
    summary = (
        f"JCL step {step_name or '(unnamed)'} executes "
        + (f"program {pgm}" if pgm else f"procedure {proc}")
        + cond_suffix
        + (f" · {util_note}." if util_note else ".")
    )
    step_entry: dict[str, Any] | None = None
    if step_name:
        step_entry = bag.add(
            step_name,
            "jcl_step",
            stmt.line,
            end_line=stmt.end_line if stmt.end_line > stmt.line else None,
            signature=sig.strip(),
            summary=summary,
            attributes={"pgm": pgm, "proc": proc, "cond": cond, "parm": parm},
            overwrite=True,
        )
    if pgm and not pgm.startswith("&"):
        pgm_sum = (
            f"{util_note} (invoked by step {step_name or 'EXEC'})."
            if util_note
            else f"Program executed via EXEC PGM={pgm} in step {step_name or '(unnamed)'}."
        )
        bag.add(
            pgm,
            "jcl_pgm",
            stmt.line,
            signature=f"EXEC PGM={pgm}",
            summary=pgm_sum,
            attributes={
                "step": step_name,
                "cond": cond,
                "parm": parm,
                "utility": bool(util_note),
            },
        )
    if proc and not proc.startswith("&"):
        bag.add(
            proc,
            "jcl_proc",
            stmt.line,
            signature=f"EXEC PROC={proc}",
            summary=f"JCL procedure invoked by step {step_name or '(unnamed)'} (EXEC PROC={proc}).",
            attributes={"step": step_name, "cond": cond},
        )
    return step_name, step_entry


def _handle_jcl_dd(
    stmt: _JclStmt,
    step_name: str,
    step_entry: dict[str, Any] | None,
    bag: _SymbolBag,
) -> None:
    kw = _parse_macro_kwargs(stmt.operands)
    pos0 = kw.get("_POS0", "").upper()
    dsn = _unquote(kw.get("DSN", "") or kw.get("DSNAME", "")).upper()
    disp = kw.get("DISP", "").upper()
    sysout = kw.get("SYSOUT", "")
    is_dummy = pos0 == "DUMMY" or "DUMMY" in kw or dsn == "NULLFILE"
    is_instream = pos0 in ("*", "DATA")
    disp_meaning, mode = _explain_jcl_disp(disp, sysout, is_dummy, is_instream)
    if stmt.label:
        override_step, dd_short = (
            stmt.label.split(".", 1) if "." in stmt.label else ("", stmt.label)
        )
        target_part = f"DSN={dsn}" if dsn else (f"SYSOUT={sysout}" if sysout else pos0)
        dd_sig = f"//{stmt.label} DD {target_part}" + (f",DISP={disp}" if disp else "")
        prefix = (
            f"PROC step override DD {stmt.label}"
            if override_step
            else f"DD {dd_short}" + (f" in step {step_name}" if step_name else "")
        )
        dd_sum = f"{prefix}" + (f" → {dsn}" if dsn else "") + f" · {disp_meaning}."
        attrs = {
            "dd": dd_short,
            "overrideStep": override_step,
            "step": step_name,
            "dsn": dsn,
            "disp": disp,
            "sysout": sysout,
            "mode": mode,
        }
        bag.add(
            stmt.label,
            "jcl_dd",
            stmt.line,
            end_line=stmt.end_line if stmt.end_line > stmt.line else None,
            signature=dd_sig.strip(),
            summary=dd_sum,
            attributes=attrs,
        )
        if override_step:
            bag.add(
                dd_short,
                "jcl_dd",
                stmt.line,
                signature=dd_sig.strip(),
                summary=dd_sum,
                attributes=attrs,
            )
        _append_child(
            step_entry,
            name=stmt.label,
            kind="jcl_dd",
            line=stmt.line,
            signature=dd_sig.strip(),
            summary=disp_meaning,
        )
    if dsn and dsn != "NULLFILE":
        _record_jcl_dsn(bag, dsn, stmt.label, step_name, disp, disp_meaning, stmt.line)


def _record_jcl_dsn(
    bag: _SymbolBag,
    dsn: str,
    dd_label: str,
    step_name: str,
    disp: str,
    disp_meaning: str,
    line: int,
) -> None:
    is_temp = dsn.startswith("&&")
    sig = f"DSN={dsn}" + (f",DISP={disp}" if disp else "")
    dsn_sum = (
        f"{'Temporary JCL' if is_temp else 'z/OS'} dataset {dsn}"
        + (f" (DD {dd_label})" if dd_label else "")
        + f" · {disp_meaning}."
    )
    attrs = {
        "dsn": dsn,
        "dd": dd_label,
        "step": step_name,
        "disp": disp,
        "temporary": is_temp,
    }
    bag.add(dsn, "jcl_dsn", line, signature=sig, summary=dsn_sum, attributes=attrs)
    if "(" in dsn and not is_temp:
        base = dsn.split("(", 1)[0].strip()
        if base:
            bag.add(
                base,
                "jcl_dsn",
                line,
                signature=sig,
                summary=f"Base dataset / GDG sphere {base} (referenced as {dsn}) · {disp_meaning}.",
                attributes={**attrs, "baseDsn": base},
            )


def _extract_jcl_symbols(
    lines: list[str], bag: _SymbolBag, _ctx: _IncludeContext
) -> None:
    stmts = _iter_jcl_statements(lines)
    step_name = ""
    step_entry: dict[str, Any] | None = None
    for stmt in stmts:
        if stmt.op == "JOB" and stmt.label:
            kw = _parse_macro_kwargs(stmt.operands)
            bag.add(
                stmt.label,
                "jcl_job",
                stmt.line,
                end_line=stmt.end_line if stmt.end_line > stmt.line else None,
                signature=f"//{stmt.label} JOB {stmt.operands}".strip(),
                summary=f"z/OS batch JOB {stmt.label}.",
                attributes={
                    "class": kw.get("CLASS", ""),
                    "msgclass": kw.get("MSGCLASS", ""),
                    "cond": kw.get("COND", ""),
                },
            )
        elif stmt.op in ("PROC", "SET"):
            _handle_jcl_proc_or_set(stmt, bag)
        elif stmt.op == "EXEC":
            if step_entry is not None and stmt.line > int(step_entry["line"]):
                step_entry["endLine"] = stmt.line - 1
            step_name, step_entry = _handle_jcl_exec(stmt, bag)
        elif stmt.op == "DD":
            _handle_jcl_dd(stmt, step_name, step_entry, bag)
        elif stmt.op == "PEND" and step_entry is not None:
            step_entry["endLine"] = stmt.line
            step_entry = None
        for m_sym in _JCL_SYM_REF_RE.finditer(stmt.operands):
            _add_jcl_symbolic(
                bag, m_sym.group(1), "", stmt.line, "reference", overwrite=False
            )
    if step_entry is not None and lines and len(lines) > int(step_entry["line"]):
        step_entry["endLine"] = len(lines)


# ============================================================================
# 2. PL/I Extractor
# ============================================================================

_PLI_INC_RE = re.compile(
    r"%\s*X?INCLUDE\s+([^;]+);",
    re.IGNORECASE,
)
_PLI_PROC_STMT_RE = re.compile(
    r"^\s*(?:([A-Z@#$][A-Z0-9@#$_]*)\s*:\s*)+(PROC(?:EDURE)?|ENTRY)\b(.*)$",
    re.IGNORECASE | re.DOTALL,
)
_PLI_DCL_STMT_RE = re.compile(
    r"^\s*(?:[A-Z@#$][A-Z0-9@#$_]*\s*:\s*)*(?:DCL|DECLARE)\s+(.+)$",
    re.IGNORECASE | re.DOTALL,
)
_PLI_BLOCK_OPEN_RE = re.compile(
    r"^\s*(?:[A-Z0-9@#$_]+\s*:\s*)*(?:DO|BEGIN|SELECT)\b", re.I
)
_PLI_END_STMT_RE = re.compile(
    r"^\s*(?:[A-Z0-9@#$_]+\s*:\s*)*END(?:\s+([A-Z@#$][A-Z0-9@#$_]*))?\s*$",
    re.IGNORECASE,
)
_PLI_TYPE_RE = re.compile(
    r"\b("
    r"(?:FIXED|FLOAT)\s+(?:BIN(?:ARY)?|DEC(?:IMAL)?)(?:\s*\([^)]*\))?"
    r"|(?:CHAR(?:ACTER)?|BIT|GRAPHIC|WIDECHAR)(?:\s*\([^)]*\))?(?:\s+VAR(?:YING)?)?"
    r"|PIC(?:TURE)?\s*'[^']*'"
    r"|PTR|POINTER|OFFSET(?:\s*\([^)]*\))?|AREA(?:\s*\([^)]*\))?|LABEL|FORMAT|HANDLE(?:\s*\([^)]*\))?"
    r")",
    re.IGNORECASE,
)
_PLI_BASED_RE = re.compile(r"\bBASED(?:\s*\(\s*([^)]+)\s*\))?", re.IGNORECASE)
_PLI_INIT_RE = re.compile(r"\bINIT(?:IAL)?\s*\(([^)]*)\)", re.IGNORECASE)
_PLI_OPTIONS_RE = re.compile(r"\bOPTIONS\s*\(([^)]*)\)", re.IGNORECASE)
_PLI_RETURNS_RE = re.compile(r"\bRETURNS\s*\(([^)]*)\)", re.IGNORECASE)
_PLI_INCLUDE_SUFFIXES = (".inc", ".incl", ".plinc", ".pli", ".pl1")


def _strip_block_comments_keep_lines(lines: list[str]) -> list[str]:
    """Replace ``/* ... */`` comments outside quotes with spaces, keeping line count."""
    cleaned: list[str] = []
    in_comment = False
    for raw in lines:
        line = raw[:72] if len(raw) == 80 and raw[72:80].isdigit() else raw
        buf: list[str] = []
        quote: str | None = None
        i = 0
        n = len(line)
        while i < n:
            ch = line[i]
            nxt = line[i + 1] if i + 1 < n else ""
            if in_comment:
                if ch == "*" and nxt == "/":
                    in_comment = False
                    buf.append("  ")
                    i += 2
                    continue
                buf.append(" ")
            elif quote is not None:
                buf.append(ch)
                if ch == quote:
                    quote = None
            elif ch in ("'", '"'):
                quote = ch
                buf.append(ch)
            elif ch == "/" and nxt == "*":
                in_comment = True
                buf.append("  ")
                i += 2
                continue
            else:
                buf.append(ch)
            i += 1
        cleaned.append("".join(buf))
    return cleaned


def _scan_semicolon_line(
    line: str,
    lineno: int,
    buf: list[str],
    start_line: int,
    quote: str | None,
    stmts: list[tuple[int, int, str]],
) -> tuple[int, str | None]:
    for ch in line:
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            start_line = start_line or lineno
            quote = ch
            buf.append(ch)
        elif ch == ";":
            text = "".join(buf).strip()
            if text:
                stmts.append((start_line or lineno, lineno, text))
            buf.clear()
            start_line = 0
        elif start_line or not ch.isspace():
            start_line = start_line or lineno
            buf.append(ch)
    if start_line:
        buf.append("\n")
    return start_line, quote


def _iter_semicolon_statements(
    cleaned_lines: list[str],
) -> list[tuple[int, int, str]]:
    """Yield ``(start_line, end_line, text)`` for ``;``-terminated statements."""
    stmts: list[tuple[int, int, str]] = []
    buf: list[str] = []
    start_line = 0
    quote: str | None = None
    for lineno, line in enumerate(cleaned_lines, 1):
        start_line, quote = _scan_semicolon_line(
            line, lineno, buf, start_line, quote, stmts
        )
    tail = "".join(buf).strip()
    if tail and start_line:
        stmts.append((start_line, len(cleaned_lines), tail))
    return stmts


def _handle_pli_includes(
    cleaned_lines: list[str], bag: _SymbolBag, ctx: _IncludeContext
) -> None:
    joined = "\n".join(cleaned_lines)
    for m in _PLI_INC_RE.finditer(joined):
        lineno = joined.count("\n", 0, m.start()) + 1
        for token in re.split(r"[,\s]+", m.group(1).strip()):
            tok = token.strip().strip("'\";")
            if not tok:
                continue
            dd_m = re.match(r"^([A-Z0-9@#$_]+)\(([A-Z0-9@#$_]+)\)$", tok, re.I)
            ddname, member = (
                (dd_m.group(1).upper(), dd_m.group(2).upper())
                if dd_m
                else ("", tok.upper())
            )
            resolved_rel = ""
            inc_data = (
                _resolve_include_lines(member, _PLI_INCLUDE_SUFFIXES, ctx)
                if len(bag.included) < MAX_INCLUDE_FILES
                else None
            )
            if inc_data is not None:
                resolved_rel = inc_data[0]
            sig = f"%INCLUDE {ddname + '(' + member + ')' if ddname else member};"
            summary = f"PL/I preprocessor include member {member}" + (
                f" ({resolved_rel})." if resolved_rel else "."
            )
            bag.add(
                member,
                "pli_include",
                lineno,
                signature=sig,
                summary=summary,
                attributes={
                    "member": member,
                    "ddname": ddname,
                    "resolvedPath": resolved_rel,
                },
            )
            if inc_data is not None and resolved_rel not in bag.included:
                bag.included.append(resolved_rel)
                sub_bag = _SymbolBag(source_path=resolved_rel, cap=bag.cap)
                sub_ctx = _IncludeContext(
                    repo=ctx.repo,
                    rel_path=resolved_rel,
                    graph=ctx.graph,
                    exclude_dirs=ctx.exclude_dirs,
                    depth=ctx.depth + 1,
                )
                _extract_pli_symbols(inc_data[1], sub_bag, sub_ctx)
                for s_name, s_entry in sub_bag.symbols.items():
                    s_attrs = {**s_entry["attributes"], "fromInclude": True}
                    bag.add(
                        s_name,
                        s_entry["kind"],
                        s_entry["line"],
                        end_line=s_entry["endLine"],
                        signature=s_entry["signature"],
                        summary=s_entry["summary"],
                        attributes=s_attrs,
                        children=s_entry["children"],
                        source_override=resolved_rel,
                    )


def _extract_kw_parens(kw_pattern: str, text: str) -> str:
    m = re.search(rf"\b(?:{kw_pattern})\s*\(", text, re.IGNORECASE)
    if m is None:
        return ""
    inner, _after = _extract_balanced_parens(text, m.end() - 1)
    return inner.strip()


def _handle_pli_proc(
    m_proc: re.Match[str],
    start_ln: int,
    end_ln: int,
    bag: _SymbolBag,
    block_stack: list[tuple[str, dict[str, Any] | None]],
) -> None:
    label = m_proc.group(1).upper()
    kw = m_proc.group(2).upper()
    tail = " ".join(m_proc.group(3).split())
    is_entry = kw == "ENTRY"
    params: list[str] = []
    p_match = re.match(r"^\(\s*([^)]*)\s*\)", tail)
    if p_match and p_match.group(1).strip():
        params = [p.strip().upper() for p in p_match.group(1).split(",") if p.strip()]
    options = _extract_kw_parens("OPTIONS", tail)
    returns = _extract_kw_parens("RETURNS", tail)
    sig_parts = [f"{label}: {kw}"]
    if params:
        sig_parts.append(f"({', '.join(params)})")
    if options:
        sig_parts.append(f"OPTIONS({options})")
    if returns:
        sig_parts.append(f"RETURNS({returns})")
    sig = " ".join(sig_parts) + ";"
    kind_lbl = "PL/I entry point" if is_entry else "PL/I procedure"
    summary = (
        f"{kind_lbl} {label}"
        + (f" ({len(params)} param{'s' if len(params) != 1 else ''})" if params else "")
        + (f" · OPTIONS({options})" if options else "")
        + (f" → RETURNS({returns})" if returns else "")
        + "."
    )
    entry = bag.add(
        label,
        "pli_proc",
        start_ln,
        end_line=end_ln if is_entry and end_ln > start_ln else None,
        signature=sig,
        summary=summary,
        attributes={
            "procedureKind": "ENTRY" if is_entry else "PROCEDURE",
            "params": params,
            "options": options,
            "returns": returns,
        },
        overwrite=True,
    )
    if not is_entry:
        block_stack.append((label, entry))


def _close_pli_block(
    end_label: str,
    end_ln: int,
    block_stack: list[tuple[str, dict[str, Any] | None]],
) -> None:
    if not block_stack:
        return
    if end_label:
        target = end_label.upper()
        for idx in range(len(block_stack) - 1, -1, -1):
            b_lbl, _b_entry = block_stack[idx]
            if b_lbl == target:
                for _, closed_entry in block_stack[idx:]:
                    if closed_entry is not None:
                        closed_entry["endLine"] = end_ln
                del block_stack[idx:]
                return
    _lbl, top_entry = block_stack.pop()
    if top_entry is not None:
        top_entry["endLine"] = end_ln


def _parse_pli_dcl_item(
    raw_item: str,
    stmt_line: int,
    level_stack: list[tuple[int, dict[str, Any]]],
    bag: _SymbolBag,
) -> None:
    text = " ".join(raw_item.split())
    if not text:
        return
    lvl_m = re.match(r"^(\d+)\s+(.+)$", text)
    level = int(lvl_m.group(1)) if lvl_m else None
    rest = lvl_m.group(2) if lvl_m else text
    names, attr_tail = _extract_pli_dcl_names(rest)
    if not names:
        return
    dims = ""
    dim_m = re.match(r"^(\([^)]*\))\s*(.*)$", attr_tail)
    if dim_m:
        dims = dim_m.group(1).strip()
        attr_tail = dim_m.group(2).strip()
    if re.search(
        r"(?<![A-Z0-9_])FILE(?![A-Z0-9_])", _mask_parens_and_quotes(attr_tail), re.I
    ):
        for nm in names:
            _add_pli_file_symbol(nm, attr_tail, stmt_line, bag)
        return
    parent_entry = _unwind_pli_levels(level, level_stack)
    parent_name = str(parent_entry["name"]) if parent_entry is not None else ""
    last_entry: dict[str, Any] | None = None
    for nm in names:
        last_entry = _add_pli_var_symbol(
            nm, level, dims, attr_tail, parent_name, parent_entry, stmt_line, bag
        )
    if level is not None and last_entry is not None:
        level_stack.append((level, last_entry))


def _mask_parens_and_quotes(text: str) -> str:
    out: list[str] = []
    depth = 0
    quote: str | None = None
    for ch in text:
        if quote is not None:
            out.append(" ")
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
            out.append(" ")
        elif ch == "(":
            depth += 1
            out.append(" ")
        elif ch == ")":
            depth = max(0, depth - 1)
            out.append(" ")
        else:
            out.append(" " if depth > 0 else ch)
    return "".join(out)


def _extract_pli_dcl_names(rest: str) -> tuple[list[str], str]:
    if rest.startswith("("):
        close = rest.find(")")
        if close <= 1:
            return [], ""
        names = [
            tok.strip().upper()
            for tok in rest[1:close].split(",")
            if re.match(r"^[A-Z@#$][A-Z0-9@#$_]*$", tok.strip(), re.I)
        ]
        return names, rest[close + 1 :].strip()
    id_m = re.match(r"^([A-Z@#$][A-Z0-9@#$_]*)\b\s*(.*)$", rest, re.I)
    if not id_m:
        return [], ""
    return [id_m.group(1).upper()], id_m.group(2).strip()


def _unwind_pli_levels(
    level: int | None, level_stack: list[tuple[int, dict[str, Any]]]
) -> dict[str, Any] | None:
    if level is None:
        level_stack.clear()
        return None
    while level_stack and level_stack[-1][0] >= level:
        level_stack.pop()
    return level_stack[-1][1] if level_stack else None


def _add_pli_file_symbol(name: str, attr_tail: str, line: int, bag: _SymbolBag) -> None:
    up_tail = attr_tail.upper()
    traits = [
        kw
        for kw in (
            "RECORD",
            "STREAM",
            "INPUT",
            "OUTPUT",
            "UPDATE",
            "SEQUENTIAL",
            "DIRECT",
            "KEYED",
            "PRINT",
            "EXTERNAL",
        )
        if re.search(rf"\b{kw}\b", up_tail)
    ]
    env_val = _extract_kw_parens("ENV|ENVIRONMENT", attr_tail)
    sig = f"DCL {name} {attr_tail}".strip() + ";"
    desc = " ".join(traits) if traits else "FILE"
    summary = f"PL/I {desc} file declaration" + (
        f" · ENV({env_val})." if env_val else "."
    )
    bag.add(
        name,
        "pli_file",
        line,
        signature=sig,
        summary=summary,
        attributes={"traits": traits, "env": env_val},
    )


def _add_pli_var_symbol(
    name: str,
    level: int | None,
    dims: str,
    attr_tail: str,
    parent_name: str,
    parent_entry: dict[str, Any] | None,
    line: int,
    bag: _SymbolBag,
) -> dict[str, Any] | None:
    type_m = _PLI_TYPE_RE.search(attr_tail)
    dtype = " ".join(type_m.group(1).upper().split()) if type_m else ""
    based_m = _PLI_BASED_RE.search(attr_tail)
    based_ptr = (based_m.group(1) or "").strip().upper() if based_m else ""
    init_val = _extract_kw_parens("INIT|INITIAL", attr_tail)
    up_tail = attr_tail.upper()
    storage = (
        f"BASED({based_ptr})"
        if based_m and based_ptr
        else (
            "BASED"
            if based_m
            else next(
                (
                    s
                    for s in ("STATIC", "AUTOMATIC", "CONTROLLED", "DEFINED")
                    if re.search(rf"\b{s}\b", up_tail)
                ),
                "",
            )
        )
    )
    scope = (
        "EXTERNAL"
        if re.search(r"\bEXT(?:ERNAL)?\b", up_tail)
        else ("INTERNAL" if re.search(r"\bINT(?:ERNAL)?\b", up_tail) else "")
    )
    effective_type = dtype or ("STRUCTURE" if level is not None else "VARIABLE")
    lvl_prefix = f"{level} " if level is not None else ""
    sig = f"DCL {lvl_prefix}{name}{dims} {attr_tail}".strip() + ";"
    summary_parts = [f"PL/I {effective_type}"]
    if dims:
        summary_parts.append(f"dim {dims}")
    if storage:
        summary_parts.append(storage)
    if scope:
        summary_parts.append(scope)
    if init_val:
        summary_parts.append(f"INIT({init_val})")
    if parent_name:
        summary_parts.append(f"in {parent_name}")
    summary = " · ".join(summary_parts) + "."
    entry = bag.add(
        name,
        "pli_var",
        line,
        signature=sig,
        summary=summary,
        attributes={
            "level": level,
            "dataType": effective_type,
            "dimensions": dims,
            "storage": storage,
            "based": based_ptr,
            "scope": scope,
            "init": init_val,
            "parent": parent_name,
        },
    )
    if parent_entry is not None:
        if parent_entry["attributes"].get("dataType") in ("", "VARIABLE"):
            parent_entry["attributes"]["dataType"] = "STRUCTURE"
        _append_child(
            parent_entry,
            name=name,
            kind="pli_var",
            line=line,
            signature=sig,
            summary=effective_type + (f" INIT({init_val})" if init_val else ""),
        )
    return entry


def _extract_pli_symbols(
    lines: list[str], bag: _SymbolBag, ctx: _IncludeContext
) -> None:
    cleaned = _strip_block_comments_keep_lines(lines)
    _handle_pli_includes(cleaned, bag, ctx)
    block_stack: list[tuple[str, dict[str, Any] | None]] = []
    for start_ln, end_ln, stmt in _iter_semicolon_statements(cleaned):
        if stmt.lstrip().startswith("%"):
            continue
        m_proc = _PLI_PROC_STMT_RE.match(stmt)
        if m_proc:
            _handle_pli_proc(m_proc, start_ln, end_ln, bag, block_stack)
            continue
        m_end = _PLI_END_STMT_RE.match(stmt)
        if m_end:
            _close_pli_block(m_end.group(1) or "", end_ln, block_stack)
            continue
        if _PLI_BLOCK_OPEN_RE.match(stmt):
            block_stack.append(("", None))
            continue
        m_dcl = _PLI_DCL_STMT_RE.match(stmt)
        if m_dcl:
            level_stack: list[tuple[int, dict[str, Any]]] = []
            for item in _split_top_level_commas(m_dcl.group(1)):
                _parse_pli_dcl_item(item, start_ln, level_stack, bag)


# ============================================================================
# 3. HLASM / Assembler Extractor
# ============================================================================

_ASM_LINE_RE = re.compile(
    r"^([A-Z@#$&_][A-Z0-9@#$&_]{0,62})?(?:[ \t]+([A-Z@#$][A-Z0-9@#$]*)(?:[ \t]+(.*))?)?$",
    re.IGNORECASE,
)
_ASM_STORAGE_RE = re.compile(
    r"^(?P<dup>\d+)?(?P<type>FD|AD|VD|CA|CE|[FHDECXBPZAYVSQ])"
    r"(?:L\.?(?P<len>\d+))?(?P<lit>'(?:''|[^'])*'|\([^)]*\))?",
    re.IGNORECASE,
)
_ASM_REG_LABEL_RE = re.compile(r"^(?:R|REG|GR)(1[0-5]|[0-9])$", re.IGNORECASE)
_ASM_COPY_SUFFIXES = (".mac", ".maclib", ".asm", ".hlasm", ".asmcopy", ".cpy")

_ASM_TYPES: dict[str, tuple[str, str, int]] = {
    "F": ("Fullword", "Fullwords", 4),
    "FD": ("64-bit Doubleword", "64-bit Doublewords", 8),
    "H": ("Halfword", "Halfwords", 2),
    "D": ("Doubleword", "Doublewords", 8),
    "E": ("Short Float", "Short Floats", 4),
    "C": ("Character", "Character fields", 1),
    "CA": ("ASCII Character", "ASCII Character fields", 1),
    "CE": ("EBCDIC Character", "EBCDIC Character fields", 1),
    "X": ("Hexadecimal", "Hexadecimal fields", 1),
    "B": ("Binary", "Binary fields", 1),
    "P": ("Packed Decimal", "Packed Decimal fields", 1),
    "Z": ("Zoned Decimal", "Zoned Decimal fields", 1),
    "A": ("Address constant", "Address constants", 4),
    "AD": ("64-bit Address constant", "64-bit Address constants", 8),
    "Y": ("Halfword Address", "Halfword Addresses", 2),
    "V": ("External V-con Address", "External V-con Addresses", 4),
    "VD": ("64-bit External V-con", "64-bit External V-cons", 8),
    "S": ("Base-displacement S-con", "Base-displacement S-cons", 2),
    "Q": ("DXD Offset Q-con", "DXD Offset Q-cons", 4),
}

_ZOS_REGISTER_ROLES: dict[int, str] = {
    0: "Work / system parameter register (volatile across calls)",
    1: "Parameter list pointer (R1 -> PLIST address on CALL; volatile)",
    2: "General-purpose work / base register (callee-saved)",
    3: "General-purpose work / base register (callee-saved)",
    4: "General-purpose work / base register (callee-saved)",
    5: "General-purpose work / base register (callee-saved)",
    6: "General-purpose work / base register (callee-saved)",
    7: "General-purpose work / base register (callee-saved)",
    8: "General-purpose work / base register (callee-saved)",
    9: "General-purpose work / base register (callee-saved)",
    10: "General-purpose work / base register (callee-saved)",
    11: "General-purpose work / base register (callee-saved)",
    12: "Conventional program base / LE CAA register (callee-saved)",
    13: "Caller 72-byte register save area pointer (18F save area)",
    14: "Return address to caller (set by BALR/BASR R14,R15)",
    15: "Entry point address on call; return code (RC) on exit",
}


@dataclass(frozen=True)
class _MacroStmt:
    line: int
    end_line: int
    label: str
    op: str
    operands: str
    remark: str


def _split_macro_card(raw: str) -> tuple[str, bool]:
    if len(raw) == 80 and (not raw[72:80].strip() or raw[72:80].isdigit()):
        return raw[:71], raw[71] != " "
    if (
        len(raw) == 72
        and raw[71] != " "
        and (raw[70] == " " or raw[:71].rstrip().endswith(","))
    ):
        return raw[:71], True
    return raw, False


def _iter_macro_statements(lines: list[str]) -> list[_MacroStmt]:
    """Assemble HLASM / BMS / MFS / DBD / PSB lines with col-72 and comma continuation."""
    stmts: list[_MacroStmt] = []
    idx = 0
    total = len(lines)
    while idx < total:
        raw = lines[idx]
        lineno = idx + 1
        idx += 1
        if not raw.strip() or raw.startswith("*") or raw.startswith(".*"):
            continue
        body, has_col72 = _split_macro_card(raw)
        m = _ASM_LINE_RE.match(body.rstrip())
        if m is None or not m.group(2):
            continue
        label = (m.group(1) or "").strip().upper()
        op = m.group(2).upper()
        ops, remark = _strip_first_unquoted_space((m.group(3) or "").lstrip())
        end_ln = lineno
        while idx < total and (has_col72 or ops.endswith(",")):
            nxt_raw = lines[idx]
            if nxt_raw.startswith("*") or nxt_raw.startswith(".*"):
                idx += 1
                continue
            nxt_body, has_col72 = _split_macro_card(nxt_raw)
            cont_slice = (
                nxt_body[15:]
                if len(nxt_body) > 15 and nxt_body[:15].strip() == ""
                else nxt_body.lstrip()
            )
            cont_ops, _rem = _strip_first_unquoted_space(cont_slice.lstrip())
            ops += cont_ops
            end_ln = idx + 1
            idx += 1
        stmts.append(_MacroStmt(lineno, end_ln, label, op, ops, remark))
    return stmts


def _implicit_literal_bytes(tcode: str, lit: str) -> int:
    if not lit or not lit.startswith("'") or not lit.endswith("'"):
        return 1
    inner = lit[1:-1].replace("''", "'")
    if tcode == "X":
        hex_chars = re.sub(r"\s+", "", inner)
        return max(1, (len(hex_chars) + 1) // 2)
    if tcode == "B":
        bits = re.sub(r"\s+", "", inner)
        return max(1, (len(bits) + 7) // 8)
    if tcode == "P":
        digits = sum(1 for ch in inner if ch.isdigit())
        return max(1, (digits // 2) + 1)
    return max(1, len(inner))


def _decode_asm_storage(opcode: str, operand: str) -> dict[str, Any]:
    token = _split_top_level_commas(operand)[0].strip() if operand else ""
    m = _ASM_STORAGE_RE.match(token)
    if m is None:
        return {
            "directive": opcode,
            "rawOperand": operand,
            "multiplicity": 1,
            "typeCode": "",
            "typeName": opcode,
            "unitBytes": None,
            "totalBytes": None,
            "constant": "",
            "decoded": f"{opcode} {operand}".strip(),
        }
    dup = int(m.group("dup")) if m.group("dup") is not None else 1
    tcode = m.group("type").upper()
    singular, plural, default_len = _ASM_TYPES.get(
        tcode, (f"Type {tcode}", f"Type {tcode}", 1)
    )
    lit = m.group("lit") or ""
    explicit_len = int(m.group("len")) if m.group("len") is not None else None
    if explicit_len is not None:
        unit_bytes = explicit_len
    elif lit and tcode in ("C", "CA", "CE", "X", "B", "P", "Z"):
        unit_bytes = _implicit_literal_bytes(tcode, lit)
    else:
        unit_bytes = default_len
    total_bytes = dup * unit_bytes
    if dup == 0:
        decoded = f"0-byte {singular} alignment boundary"
    elif dup > 1 and explicit_len is None:
        decoded = f"{dup} {plural} ({total_bytes} bytes)"
    elif dup > 1:
        decoded = f"{dup} × {unit_bytes}-byte {singular} ({total_bytes} bytes)"
    else:
        decoded = f"{unit_bytes}-byte {singular}"
    return {
        "directive": opcode,
        "rawOperand": operand,
        "multiplicity": dup,
        "typeCode": tcode,
        "typeName": singular,
        "unitBytes": unit_bytes,
        "totalBytes": total_bytes,
        "constant": lit,
        "decoded": decoded,
    }


def _handle_asm_equ(
    stmt: _MacroStmt,
    sec_name: str,
    sec_entry: dict[str, Any] | None,
    bag: _SymbolBag,
) -> None:
    reg_num: int | None = None
    m_reg = _ASM_REG_LABEL_RE.match(stmt.label)
    val_clean = stmt.operands.strip()
    if m_reg:
        reg_num = int(m_reg.group(1))
    elif val_clean.isdigit() and stmt.label.startswith("R") and int(val_clean) <= 15:
        reg_num = int(val_clean)
    role = _ZOS_REGISTER_ROLES.get(reg_num, "") if reg_num is not None else ""
    sig = f"{stmt.label} EQU {val_clean}"
    if role:
        summary = (
            f"Register equate {stmt.label} = {val_clean} · z/OS convention: {role}."
        )
    else:
        summary = (
            f"Assembler equate {stmt.label} = {val_clean}"
            + (f" in {sec_name}" if sec_name else "")
            + (f" · {stmt.remark}" if stmt.remark else "")
            + "."
        )
    bag.add(
        stmt.label,
        "asm_equ",
        stmt.line,
        signature=sig,
        summary=summary,
        attributes={
            "value": val_clean,
            "register": reg_num,
            "registerRole": role,
            "section": sec_name,
            "comment": stmt.remark,
        },
        overwrite=True,
    )
    _append_child(
        sec_entry,
        name=stmt.label,
        kind="asm_equ",
        line=stmt.line,
        signature=sig,
        summary=role or f"= {val_clean}",
    )


def _handle_asm_label(
    stmt: _MacroStmt,
    sec_name: str,
    sec_entry: dict[str, Any] | None,
    bag: _SymbolBag,
) -> None:
    if stmt.op in ("DS", "DC"):
        info = _decode_asm_storage(stmt.op, stmt.operands)
        sig = f"{stmt.label} {stmt.op} {stmt.operands}".strip()
        summary = (
            f"{info['decoded']}"
            + (f" = {info['constant']}" if info["constant"] else "")
            + (f" in {sec_name}" if sec_name else "")
            + (f" · {stmt.remark}" if stmt.remark else "")
            + "."
        )
        bag.add(
            stmt.label,
            "asm_label",
            stmt.line,
            end_line=stmt.end_line if stmt.end_line > stmt.line else None,
            signature=sig,
            summary=summary,
            attributes={**info, "section": sec_name, "comment": stmt.remark},
            overwrite=True,
        )
        _append_child(
            sec_entry,
            name=stmt.label,
            kind="asm_label",
            line=stmt.line,
            signature=sig,
            summary=str(info["decoded"]),
        )
    elif stmt.op == "DCB":
        kw = _parse_macro_kwargs(stmt.operands)
        ddn = kw.get("DDNAME", "")
        dsorg = kw.get("DSORG", "")
        recfm = kw.get("RECFM", "")
        lrecl = kw.get("LRECL", "")
        sig = f"{stmt.label} DCB {stmt.operands}".strip()
        summary = (
            f"Data Control Block (DCB) for DDNAME={ddn or '?'}"
            + (f" · DSORG={dsorg}" if dsorg else "")
            + (f", RECFM={recfm}" if recfm else "")
            + (f", LRECL={lrecl}" if lrecl else "")
            + "."
        )
        bag.add(
            stmt.label,
            "asm_label",
            stmt.line,
            end_line=stmt.end_line if stmt.end_line > stmt.line else None,
            signature=sig,
            summary=summary,
            attributes={
                "directive": "DCB",
                "ddname": ddn,
                "dsorg": dsorg,
                "macrf": kw.get("MACRF", ""),
                "recfm": recfm,
                "lrecl": lrecl,
                "section": sec_name,
            },
            overwrite=True,
        )
    else:
        sig = f"{stmt.label} {stmt.op} {stmt.operands}".strip()
        bag.add(
            stmt.label,
            "asm_label",
            stmt.line,
            signature=sig,
            summary=f"HLASM label in {sec_name or 'open code'} ({stmt.op}).",
            attributes={
                "directive": stmt.op,
                "section": sec_name,
                "comment": stmt.remark,
            },
        )


def _handle_asm_copy(
    stmt: _MacroStmt, sec_name: str, bag: _SymbolBag, ctx: _IncludeContext
) -> None:
    member = stmt.operands.strip().strip("'\"").upper()
    if not member:
        return
    inc_data = (
        _resolve_include_lines(member, _ASM_COPY_SUFFIXES, ctx)
        if len(bag.included) < MAX_INCLUDE_FILES
        else None
    )
    resolved_rel = inc_data[0] if inc_data is not None else ""
    bag.add(
        member,
        "asm_copy",
        stmt.line,
        signature=f"COPY {member}",
        summary=f"HLASM COPY member {member}"
        + (f" ({resolved_rel})." if resolved_rel else "."),
        attributes={
            "member": member,
            "section": sec_name,
            "resolvedPath": resolved_rel,
        },
    )
    if inc_data is not None and resolved_rel not in bag.included:
        bag.included.append(resolved_rel)
        sub_bag = _SymbolBag(source_path=resolved_rel, cap=bag.cap)
        sub_ctx = _IncludeContext(
            repo=ctx.repo,
            rel_path=resolved_rel,
            graph=ctx.graph,
            exclude_dirs=ctx.exclude_dirs,
            depth=ctx.depth + 1,
        )
        _extract_asm_symbols(inc_data[1], sub_bag, sub_ctx)
        for s_name, s_entry in sub_bag.symbols.items():
            bag.add(
                s_name,
                s_entry["kind"],
                s_entry["line"],
                end_line=s_entry["endLine"],
                signature=s_entry["signature"],
                summary=s_entry["summary"],
                attributes={**s_entry["attributes"], "fromInclude": True},
                children=s_entry["children"],
                source_override=resolved_rel,
            )


_ASM_SECTION_DESC = {
    "CSECT": "Executable Control Section (CSECT)",
    "DSECT": "Dummy Section (DSECT) storage overlay map",
    "RSECT": "Read-only Reentrant Control Section (RSECT)",
    "START": "Initial Control Section (START)",
}


def _add_asm_macro_proto(
    stmt: _MacroStmt, bag: _SymbolBag
) -> tuple[str, dict[str, Any] | None]:
    mac_name = stmt.op
    params = [p.strip() for p in _split_top_level_commas(stmt.operands) if p.strip()]
    entry = bag.add(
        mac_name,
        "asm_section",
        stmt.line,
        signature=f"{stmt.label} {mac_name} {stmt.operands}".strip(),
        summary=f"HLASM macro definition {mac_name}.",
        attributes={"sectionKind": "MACRO", "params": params},
        overwrite=True,
    )
    return mac_name, entry


def _add_asm_section(
    stmt: _MacroStmt,
    prev_entry: dict[str, Any] | None,
    bag: _SymbolBag,
) -> tuple[str, dict[str, Any] | None]:
    if prev_entry is not None and stmt.line > int(prev_entry["line"]):
        prev_entry["endLine"] = stmt.line - 1
    sec_name = stmt.label or stmt.op
    entry = bag.add(
        sec_name,
        "asm_section",
        stmt.line,
        signature=f"{stmt.label} {stmt.op}".strip(),
        summary=f"{_ASM_SECTION_DESC[stmt.op]} {sec_name}.",
        attributes={"sectionKind": stmt.op},
        overwrite=True,
    )
    return sec_name, entry


def _extract_asm_symbols(
    lines: list[str], bag: _SymbolBag, ctx: _IncludeContext
) -> None:
    sec_name = ""
    sec_entry: dict[str, Any] | None = None
    expect_macro_proto = False
    for stmt in _iter_macro_statements(lines):
        if expect_macro_proto:
            expect_macro_proto = False
            sec_name, sec_entry = _add_asm_macro_proto(stmt, bag)
        elif stmt.op == "MACRO":
            expect_macro_proto = True
        elif stmt.op in ("MEND", "END"):
            if sec_entry is not None:
                sec_entry["endLine"] = stmt.end_line
                sec_entry = None
                sec_name = ""
        elif stmt.op in _ASM_SECTION_DESC:
            sec_name, sec_entry = _add_asm_section(stmt, sec_entry, bag)
        elif stmt.op == "COPY":
            _handle_asm_copy(stmt, sec_name, bag, ctx)
        elif stmt.op == "EQU" and stmt.label:
            _handle_asm_equ(stmt, sec_name, sec_entry, bag)
        elif stmt.label:
            _handle_asm_label(stmt, sec_name, sec_entry, bag)
    if sec_entry is not None and lines and len(lines) > int(sec_entry["line"]):
        sec_entry["endLine"] = len(lines)


# ============================================================================
# 4. SQL / DB2 DDL Extractor
# ============================================================================

_SQL_NAME_PART = r'(?:"[^"]+"|[A-Z@#$][A-Z0-9_@#$]*)'
_SQL_QNAME = rf"({_SQL_NAME_PART}(?:\s*\.\s*{_SQL_NAME_PART})?)"
_SQL_CREATE_TABLE_RE = re.compile(
    rf"^\s*CREATE\s+(?:GLOBAL\s+TEMPORARY\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?{_SQL_QNAME}\s*\(",
    re.IGNORECASE,
)
_SQL_CREATE_VIEW_RE = re.compile(
    rf"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?VIEW\s+{_SQL_QNAME}\s*(?:\(([^)]*)\))?\s+AS\b(.*)$",
    re.IGNORECASE | re.DOTALL,
)
_SQL_CREATE_ALIAS_RE = re.compile(
    rf"^\s*CREATE\s+(?:PUBLIC\s+)?(?:ALIAS|SYNONYM)\s+{_SQL_QNAME}\s+FOR\s+(?:TABLE\s+|VIEW\s+)?{_SQL_QNAME}",
    re.IGNORECASE,
)
_SQL_CREATE_INDEX_RE = re.compile(
    rf"^\s*CREATE\s+(UNIQUE\s+)?INDEX\s+{_SQL_QNAME}\s+ON\s+{_SQL_QNAME}\s*\(([^)]*)\)",
    re.IGNORECASE | re.DOTALL,
)
_SQL_CONSTRAINT_HEAD_RE = re.compile(
    r"^(?:CONSTRAINT\s+\S+\s+)?(?:PRIMARY\s+KEY|FOREIGN\s+KEY|UNIQUE|CHECK|PERIOD)\b",
    re.IGNORECASE,
)
_SQL_PK_COLS_RE = re.compile(r"\bPRIMARY\s+KEY\s*\(([^)]+)\)", re.IGNORECASE)
_SQL_TYPE_HEAD_RE = re.compile(
    r"^("
    r"(?:CHARACTER|CHAR|VARCHAR|LONG\s+VARCHAR|CLOB|GRAPHIC|VARGRAPHIC|DBCLOB|BINARY|VARBINARY|BLOB)"
    r"(?:\s+VARYING)?(?:\s*\([^)]*\))?(?:\s+FOR\s+(?:BIT|SBCS|MIXED)\s+DATA)?"
    r"|(?:DECIMAL|DEC|NUMERIC|NUM|DECFLOAT|FLOAT)(?:\s*\([^)]*\))?"
    r"|SMALLINT|INTEGER|INT|BIGINT|REAL|DOUBLE(?:\s+PRECISION)?"
    r"|DATE|TIME|TIMESTAMP(?:\s*\([^)]*\))?(?:\s+WITH(?:OUT)?\s+TIME\s+ZONE)?"
    r"|ROWID|XML|BOOLEAN"
    r")",
    re.IGNORECASE,
)
_SQL_DEFAULT_RE = re.compile(
    r"\b(?:WITH\s+)?DEFAULT(?:\s+('(?:''|[^'])*'|[+-]?\d+(?:\.\d+)?|CURRENT\s+\w+|USER|NULL|[A-Z0-9_]+))?",
    re.IGNORECASE,
)
_SQL_IN_TS_RE = re.compile(rf"\bIN\s+{_SQL_QNAME}", re.IGNORECASE)
_SQL_FROM_TBL_RE = re.compile(rf"\b(?:FROM|JOIN)\s+{_SQL_QNAME}", re.IGNORECASE)


def _strip_sql_comments_keep_lines(lines: list[str]) -> list[str]:
    no_block = _strip_block_comments_keep_lines(lines)
    cleaned: list[str] = []
    for line in no_block:
        quote: str | None = None
        i = 0
        n = len(line)
        cut = n
        while i < n:
            ch = line[i]
            if quote is not None:
                if ch == quote:
                    quote = None
            elif ch in ("'", '"'):
                quote = ch
            elif ch == "-" and i + 1 < n and line[i + 1] == "-":
                cut = i
                break
            i += 1
        cleaned.append(line[:cut])
    return cleaned


def _split_sql_qname(raw: str) -> tuple[str, str, str]:
    parts = [p.strip().strip('"').upper() for p in raw.split(".") if p.strip()]
    if len(parts) >= 2:
        return parts[-2], parts[-1], f"{parts[-2]}.{parts[-1]}"
    name = parts[0] if parts else ""
    return "", name, name


def _extract_balanced_parens(text: str, open_idx: int) -> tuple[str, str]:
    depth = 0
    quote: str | None = None
    for i in range(open_idx, len(text)):
        ch = text[i]
        if quote is not None:
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[open_idx + 1 : i], text[i + 1 :]
    return text[open_idx + 1 :], ""


def _split_top_level_commas_with_lines(
    body: str, base_line: int
) -> list[tuple[int, str]]:
    items: list[tuple[int, str]] = []
    cur_line = base_line
    for raw_piece in _split_top_level_commas(body):
        stripped = raw_piece.strip()
        if stripped:
            lead_len = len(raw_piece) - len(raw_piece.lstrip())
            items.append((cur_line + raw_piece[:lead_len].count("\n"), stripped))
        cur_line += raw_piece.count("\n")
    return items


def _handle_sql_create_table(
    m_tbl: re.Match[str],
    stmt: str,
    start_ln: int,
    end_ln: int,
    bag: _SymbolBag,
) -> None:
    schema, table, qualified = _split_sql_qname(m_tbl.group(1))
    open_idx = m_tbl.end() - 1
    body_line = start_ln + stmt[:open_idx].count("\n")
    body, after_parens = _extract_balanced_parens(stmt, open_idx)
    entries = _split_top_level_commas_with_lines(body, body_line)
    pk_cols: list[str] = []
    for _ln, item in entries:
        if _SQL_CONSTRAINT_HEAD_RE.match(item):
            m_pk = _SQL_PK_COLS_RE.search(item)
            if m_pk:
                pk_cols.extend(
                    c.strip().strip('"').upper().split()[0]
                    for c in m_pk.group(1).split(",")
                    if c.strip()
                )
    ts_m = _SQL_IN_TS_RE.search(after_parens)
    tablespace = _split_sql_qname(ts_m.group(1))[2] if ts_m else ""
    children: list[dict[str, Any]] = []
    for col_ln, item in entries:
        if _SQL_CONSTRAINT_HEAD_RE.match(item):
            continue
        col_child = _parse_sql_column(
            item, col_ln, schema, table, qualified, pk_cols, bag
        )
        if col_child is not None and len(children) < MAX_CHILDREN_PER_SYMBOL:
            children.append(col_child)
    sig = f"CREATE TABLE {qualified} ({len(children)} column{'s' if len(children) != 1 else ''})"
    summary = (
        f"DB2 table {qualified} with {len(children)} column{'s' if len(children) != 1 else ''}"
        + (f" · PK ({', '.join(pk_cols)})" if pk_cols else "")
        + (f" · IN {tablespace}" if tablespace else "")
        + "."
    )
    attrs = {
        "schema": schema,
        "tablespace": tablespace,
        "primaryKey": pk_cols,
        "columnCount": len(children),
    }
    for key in {table, qualified} if schema else {table}:
        bag.add(
            key,
            "sql_table",
            start_ln,
            end_line=end_ln if end_ln > start_ln else None,
            signature=sig,
            summary=summary,
            attributes=attrs,
            children=children,
            overwrite=True,
        )


def _parse_sql_column(
    item: str,
    col_ln: int,
    schema: str,
    table: str,
    qualified_table: str,
    pk_cols: list[str],
    bag: _SymbolBag,
) -> dict[str, Any] | None:
    norm = " ".join(item.split())
    col_m = re.match(rf"^({_SQL_NAME_PART})\s+(.+)$", norm, re.IGNORECASE)
    if not col_m:
        return None
    col_name = col_m.group(1).strip('"').upper()
    rest = col_m.group(2).strip()
    t_m = _SQL_TYPE_HEAD_RE.match(rest)
    sql_type = (
        " ".join(t_m.group(1).upper().split()) if t_m else rest.split()[0].upper()
    )
    up_rest = rest.upper()
    inline_pk = "PRIMARY KEY" in up_rest
    if inline_pk and col_name not in pk_cols:
        pk_cols.append(col_name)
    is_pk = inline_pk or col_name in pk_cols
    not_null = "NOT NULL" in up_rest or is_pk
    def_m = _SQL_DEFAULT_RE.search(rest)
    default_val = (
        (def_m.group(1).strip() if def_m.group(1) else "SYSTEM DEFAULT")
        if def_m
        else ""
    )
    sig = (
        f"{col_name} {sql_type}"
        + (" NOT NULL" if not_null else "")
        + (f" DEFAULT {default_val}" if default_val else "")
        + (" PRIMARY KEY" if is_pk else "")
    )
    col_sum = (
        f"Column of {qualified_table} · {sql_type}, {'NOT NULL' if not_null else 'nullable'}"
        + (", Primary Key" if is_pk else "")
        + (f", default {default_val}" if default_val else "")
        + "."
    )
    attrs = {
        "table": table,
        "schema": schema,
        "qualifiedTable": qualified_table,
        "dataType": sql_type,
        "notNull": not_null,
        "nullable": not not_null,
        "default": default_val,
        "primaryKey": is_pk,
    }
    bag.add(
        col_name, "sql_column", col_ln, signature=sig, summary=col_sum, attributes=attrs
    )
    bag.add(
        f"{table}.{col_name}",
        "sql_column",
        col_ln,
        signature=sig,
        summary=col_sum,
        attributes=attrs,
    )
    return {
        "name": col_name,
        "kind": "sql_column",
        "line": col_ln,
        "signature": sig,
        "summary": f"{sql_type}{' NOT NULL' if not_null else ''}{' PK' if is_pk else ''}",
    }


def _handle_sql_view_or_index(
    stmt: str, start_ln: int, end_ln: int, bag: _SymbolBag
) -> None:
    el = end_ln if end_ln > start_ln else None
    m_view = _SQL_CREATE_VIEW_RE.match(stmt)
    if m_view:
        schema, vname, qual = _split_sql_qname(m_view.group(1))
        cols = [
            c.strip().strip('"').upper()
            for c in (m_view.group(2) or "").split(",")
            if c.strip()
        ]
        sources = [
            _split_sql_qname(m.group(1))[2]
            for m in _SQL_FROM_TBL_RE.finditer(m_view.group(3) or "")
        ]
        children = [
            {
                "name": c,
                "kind": "sql_column",
                "line": start_ln,
                "signature": c,
                "summary": f"View column of {qual}",
            }
            for c in cols[:MAX_CHILDREN_PER_SYMBOL]
        ]
        sig = f"CREATE VIEW {qual}" + (f" ({', '.join(cols)})" if cols else "")
        summary = f"DB2 view {qual}" + (
            f" over {', '.join(sources)}." if sources else "."
        )
        for key in {vname, qual} if schema else {vname}:
            bag.add(
                key,
                "sql_view",
                start_ln,
                end_line=el,
                signature=sig,
                summary=summary,
                attributes={
                    "objectType": "VIEW",
                    "schema": schema,
                    "columns": cols,
                    "sources": sources,
                },
                children=children,
                overwrite=True,
            )
        return
    m_alias = _SQL_CREATE_ALIAS_RE.match(stmt)
    if m_alias:
        schema, aname, qual = _split_sql_qname(m_alias.group(1))
        target = _split_sql_qname(m_alias.group(2))[2]
        for key in {aname, qual} if schema else {aname}:
            bag.add(
                key,
                "sql_view",
                start_ln,
                end_line=el,
                signature=f"CREATE ALIAS {qual} FOR {target}",
                summary=f"DB2 alias {qual} → {target}.",
                attributes={"objectType": "ALIAS", "schema": schema, "target": target},
                overwrite=True,
            )
        return
    m_idx = _SQL_CREATE_INDEX_RE.match(stmt)
    if m_idx:
        is_unique = bool(m_idx.group(1))
        schema, iname, qual = _split_sql_qname(m_idx.group(2))
        tbl_qual = _split_sql_qname(m_idx.group(3))[2]
        raw_cols = [
            c.strip().strip('"').upper() for c in m_idx.group(4).split(",") if c.strip()
        ]
        children = [
            {
                "name": c.split()[0],
                "kind": "sql_column",
                "line": start_ln,
                "signature": c,
                "summary": "Index key",
            }
            for c in raw_cols[:MAX_CHILDREN_PER_SYMBOL]
        ]
        u_txt = "UNIQUE " if is_unique else ""
        for key in {iname, qual} if schema else {iname}:
            bag.add(
                key,
                "sql_index",
                start_ln,
                end_line=el,
                signature=f"CREATE {u_txt}INDEX {qual} ON {tbl_qual} ({', '.join(raw_cols)})",
                summary=f"DB2 {'unique ' if is_unique else ''}index {qual} on {tbl_qual} ({', '.join(raw_cols)}).",
                attributes={
                    "schema": schema,
                    "table": tbl_qual,
                    "unique": is_unique,
                    "columns": raw_cols,
                },
                children=children,
                overwrite=True,
            )


def _extract_sql_symbols(
    lines: list[str], bag: _SymbolBag, _ctx: _IncludeContext
) -> None:
    cleaned = _strip_sql_comments_keep_lines(lines)
    for start_ln, end_ln, stmt in _iter_semicolon_statements(cleaned):
        m_tbl = _SQL_CREATE_TABLE_RE.match(stmt)
        if m_tbl:
            _handle_sql_create_table(m_tbl, stmt, start_ln, end_ln, bag)
        else:
            _handle_sql_view_or_index(stmt, start_ln, end_ln, bag)


# ============================================================================
# 5. BMS & IMS MFS Extractors
# ============================================================================

_BMS_ATTRB_MEANINGS: dict[str, str] = {
    "UNPROT": "unprotected user input",
    "PROT": "protected read-only",
    "ASKIP": "auto-skip protected",
    "NUM": "numeric-only keyboard",
    "BRT": "bright high-intensity",
    "NORM": "normal intensity",
    "DRK": "dark / non-display",
    "IC": "initial cursor position",
    "FSET": "MDT pre-set (always transmitted)",
    "DET": "light-pen detectable",
}


def _parse_tuple_vals(raw: str) -> list[str]:
    cleaned = raw.strip()
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = cleaned[1:-1]
    return [p.strip().upper() for p in cleaned.split(",") if p.strip()]


def _handle_bms_field(
    stmt: _MacroStmt,
    mapset: str,
    map_name: str,
    map_entry: dict[str, Any] | None,
    bag: _SymbolBag,
) -> None:
    kw = _parse_macro_kwargs(stmt.operands)
    pos_parts = _parse_tuple_vals(kw.get("POS", ""))
    row = int(pos_parts[0]) if len(pos_parts) >= 1 and pos_parts[0].isdigit() else None
    col = int(pos_parts[1]) if len(pos_parts) >= 2 and pos_parts[1].isdigit() else None
    len_raw = kw.get("LENGTH", "")
    length = int(len_raw) if len_raw.isdigit() else len_raw
    attrb = _parse_tuple_vals(kw.get("ATTRB", ""))
    decoded = [_BMS_ATTRB_MEANINGS.get(a, a) for a in attrb]
    initial = _unquote(kw.get("INITIAL", ""))
    picin = _unquote(kw.get("PICIN", ""))
    picout = _unquote(kw.get("PICOUT", ""))
    pos_str = (
        f"({row},{col})" if row is not None and col is not None else kw.get("POS", "")
    )
    sig_parts = [f"{stmt.label} DFHMDF"]
    if pos_str:
        sig_parts.append(f"POS={pos_str}")
    if len_raw:
        sig_parts.append(f"LENGTH={len_raw}")
    if attrb:
        sig_parts.append(f"ATTRB=({','.join(attrb)})")
    sig = ",".join(
        [
            sig_parts[0] + (" " + sig_parts[1] if len(sig_parts) > 1 else ""),
            *sig_parts[2:],
        ]
    )
    loc_txt = (
        f"row {row}, col {col}"
        if row is not None and col is not None
        else f"POS={pos_str}"
    )
    summary = (
        f"BMS 3270 field in map {map_name or mapset or '?'} at {loc_txt}"
        + (f" (length {len_raw})" if len_raw else "")
        + (f" · {', '.join(decoded)}" if decoded else "")
        + (f" · INITIAL='{initial}'" if initial else "")
        + "."
    )
    bag.add(
        stmt.label,
        "bms_field",
        stmt.line,
        end_line=stmt.end_line if stmt.end_line > stmt.line else None,
        signature=sig.strip(),
        summary=summary,
        attributes={
            "mapset": mapset,
            "map": map_name,
            "pos": pos_str,
            "row": row,
            "col": col,
            "length": length,
            "attrb": attrb,
            "attrbDecoded": decoded,
            "initial": initial,
            "picin": picin,
            "picout": picout,
            "color": kw.get("COLOR", ""),
            "hilight": kw.get("HILIGHT", ""),
        },
        overwrite=True,
    )
    _append_child(
        map_entry,
        name=stmt.label,
        kind="bms_field",
        line=stmt.line,
        signature=sig.strip(),
        summary=", ".join(decoded) or f"POS={pos_str} LEN={len_raw}",
    )


def _extract_bms_symbols(
    lines: list[str], bag: _SymbolBag, _ctx: _IncludeContext
) -> None:
    mapset_name = ""
    mapset_entry: dict[str, Any] | None = None
    map_name = ""
    map_entry: dict[str, Any] | None = None
    for stmt in _iter_macro_statements(lines):
        kw = _parse_macro_kwargs(stmt.operands)
        if stmt.op == "DFHMSD":
            if kw.get("TYPE", "").upper() == "FINAL":
                if map_entry is not None:
                    map_entry["endLine"] = stmt.line
                if mapset_entry is not None:
                    mapset_entry["endLine"] = stmt.end_line
                continue
            if stmt.label:
                mapset_name = stmt.label
                mapset_entry = bag.add(
                    stmt.label,
                    "bms_mapset",
                    stmt.line,
                    signature=f"{stmt.label} DFHMSD {stmt.operands}".strip(),
                    summary=f"CICS BMS mapset {stmt.label} (MODE={kw.get('MODE', 'INOUT')}, LANG={kw.get('LANG', 'COBOL')}).",
                    attributes={
                        "type": kw.get("TYPE", ""),
                        "mode": kw.get("MODE", ""),
                        "lang": kw.get("LANG", ""),
                        "ctrl": kw.get("CTRL", ""),
                        "storage": kw.get("STORAGE", ""),
                    },
                    overwrite=True,
                )
        elif stmt.op == "DFHMDI" and stmt.label:
            if map_entry is not None:
                map_entry["endLine"] = stmt.line - 1
            map_name = stmt.label
            sz = _parse_tuple_vals(kw.get("SIZE", ""))
            rows = int(sz[0]) if len(sz) >= 1 and sz[0].isdigit() else None
            cols = int(sz[1]) if len(sz) >= 2 and sz[1].isdigit() else None
            sig = f"{stmt.label} DFHMDI {stmt.operands}".strip()
            map_entry = bag.add(
                stmt.label,
                "bms_map",
                stmt.line,
                signature=sig,
                summary=f"CICS BMS 3270 map {stmt.label} in mapset {mapset_name or '?'}"
                + (
                    f" ({rows}×{cols}, LINE={kw.get('LINE', '1')}, COLUMN={kw.get('COLUMN', '1')})."
                    if rows and cols
                    else "."
                ),
                attributes={
                    "mapset": mapset_name,
                    "size": kw.get("SIZE", ""),
                    "rows": rows,
                    "cols": cols,
                    "linePos": kw.get("LINE", ""),
                    "columnPos": kw.get("COLUMN", ""),
                    "ctrl": kw.get("CTRL", ""),
                },
                overwrite=True,
            )
            _append_child(
                mapset_entry,
                name=stmt.label,
                kind="bms_map",
                line=stmt.line,
                signature=sig,
                summary=f"SIZE={kw.get('SIZE', '24,80')}",
            )
        elif stmt.op == "DFHMDF" and stmt.label:
            _handle_bms_field(stmt, mapset_name, map_name, map_entry, bag)


def _handle_mfs_dev_div(
    stmt: _MacroStmt,
    kw: dict[str, str],
    fmt_name: str,
    fmt_entry: dict[str, Any] | None,
    bag: _SymbolBag,
) -> None:
    if fmt_entry is not None and kw.get("TYPE"):
        if stmt.op == "DEV":
            fmt_entry["attributes"]["devType"] = kw["TYPE"]
        elif stmt.op == "DIV":
            fmt_entry["attributes"]["divType"] = kw["TYPE"]
    if stmt.label:
        bag.add(
            stmt.label,
            "mfs_fmt",
            stmt.line,
            signature=f"{stmt.label} {stmt.op} {stmt.operands}".strip(),
            summary=f"IMS MFS {stmt.op} block {stmt.label} in format {fmt_name or '?'} (TYPE={kw.get('TYPE', '')}).",
            attributes={"macro": stmt.op, "fmt": fmt_name, "type": kw.get("TYPE", "")},
        )


def _handle_mfs_msg_stmt(
    stmt: _MacroStmt,
    kw: dict[str, str],
    msg_name: str,
    msg_entry: dict[str, Any] | None,
    bag: _SymbolBag,
) -> tuple[str, dict[str, Any] | None]:
    if stmt.op == "MSG" and stmt.label:
        entry = bag.add(
            stmt.label,
            "mfs_msg",
            stmt.line,
            signature=f"{stmt.label} MSG {stmt.operands}".strip(),
            summary=f"IMS MFS {kw.get('TYPE', 'MESSAGE')} descriptor {stmt.label} (SOR={kw.get('SOR', '')}, NXT={kw.get('NXT', '')}).",
            attributes={
                "macro": "MSG",
                "type": kw.get("TYPE", ""),
                "sor": kw.get("SOR", ""),
                "nxt": kw.get("NXT", ""),
            },
            overwrite=True,
        )
        return stmt.label, entry
    if stmt.label:
        bag.add(
            stmt.label,
            "mfs_msg",
            stmt.line,
            signature=f"{stmt.label} {stmt.op} {stmt.operands}".strip(),
            summary=f"IMS MFS {stmt.op} {stmt.label} in message {msg_name or '?'}.",
            attributes={"macro": stmt.op, "msg": msg_name},
        )
    return msg_name, msg_entry


def _extract_mfs_symbols(
    lines: list[str], bag: _SymbolBag, _ctx: _IncludeContext
) -> None:
    fmt_name = ""
    fmt_entry: dict[str, Any] | None = None
    msg_name = ""
    msg_entry: dict[str, Any] | None = None
    for stmt in _iter_macro_statements(lines):
        kw = _parse_macro_kwargs(stmt.operands)
        if stmt.op == "FMT" and stmt.label:
            fmt_name = stmt.label
            fmt_entry = bag.add(
                stmt.label,
                "mfs_fmt",
                stmt.line,
                signature=f"{stmt.label} FMT",
                summary=f"IMS MFS device format definition {stmt.label}.",
                attributes={"macro": "FMT", "devType": "", "divType": ""},
                overwrite=True,
            )
        elif stmt.op in ("DEV", "DIV", "DPAGE"):
            _handle_mfs_dev_div(stmt, kw, fmt_name, fmt_entry, bag)
        elif stmt.op == "FMTEND" and fmt_entry is not None:
            fmt_entry["endLine"] = stmt.line
        elif stmt.op in ("MSG", "LPAGE", "SEG"):
            msg_name, msg_entry = _handle_mfs_msg_stmt(
                stmt, kw, msg_name, msg_entry, bag
            )
        elif stmt.op == "MSGEND" and msg_entry is not None:
            msg_entry["endLine"] = stmt.line
        elif stmt.op in ("DFLD", "MFLD"):
            _handle_mfs_field(stmt, kw, fmt_name, fmt_entry, msg_name, msg_entry, bag)


def _handle_mfs_field(
    stmt: _MacroStmt,
    kw: dict[str, str],
    fmt_name: str,
    fmt_entry: dict[str, Any] | None,
    msg_name: str,
    msg_entry: dict[str, Any] | None,
    bag: _SymbolBag,
) -> None:
    pos0 = kw.get("_POS0", "")
    fld_name = stmt.label
    if not fld_name and stmt.op == "MFLD" and pos0 and not pos0.startswith("'"):
        cand = _parse_tuple_vals(pos0)[0] if pos0.startswith("(") else pos0
        if re.match(r"^[A-Z@#$][A-Z0-9@#$]*$", cand, re.I):
            fld_name = cand.upper()
    if not fld_name:
        return
    lth = kw.get("LTH", "")
    pos = kw.get("POS", "")
    attr = kw.get("ATTR", "")
    sig = f"{stmt.label} {stmt.op} {stmt.operands}".strip()
    owner = fmt_name if stmt.op == "DFLD" else msg_name
    summary = (
        f"IMS MFS {'device' if stmt.op == 'DFLD' else 'message'} field {fld_name}"
        + (f" in {owner}" if owner else "")
        + (f" · POS={pos}" if pos else "")
        + (f" · LTH={lth}" if lth else "")
        + (f" · ATTR={attr}" if attr else "")
        + "."
    )
    bag.add(
        fld_name,
        "mfs_field",
        stmt.line,
        signature=sig,
        summary=summary,
        attributes={
            "macro": stmt.op,
            "fmt": fmt_name if stmt.op == "DFLD" else "",
            "msg": msg_name if stmt.op == "MFLD" else "",
            "pos": pos,
            "lth": lth,
            "attr": attr,
            "literal": _unquote(pos0) if pos0.startswith("'") else "",
        },
        overwrite=bool(stmt.label),
    )
    _append_child(
        fmt_entry if stmt.op == "DFLD" else msg_entry,
        name=fld_name,
        kind="mfs_field",
        line=stmt.line,
        signature=sig,
        summary=f"{stmt.op} LTH={lth or '?'}",
    )


# ============================================================================
# 6. IMS DBD / PSB & CICS CSD Extractors
# ============================================================================

_IMS_FIELD_TYPES = {
    "C": "Character",
    "P": "Packed Decimal",
    "Z": "Zoned Decimal",
    "X": "Hexadecimal",
    "F": "Fullword Binary",
    "H": "Halfword Binary",
}
_PROCOPT_LETTERS = {
    "A": "All (Get, Insert, Replace, Delete)",
    "G": "Get (Read)",
    "I": "Insert",
    "R": "Replace (Update)",
    "D": "Delete",
    "L": "Initial Load",
    "P": "Path calls",
    "O": "Read-only without integrity lock",
    "N": "Retry on concurrent update",
    "T": "Retry twice on concurrent update",
    "E": "Exclusive access",
    "K": "Key-only sensitivity",
}


def _decode_ims_procopt(procopt: str) -> str:
    clean = procopt.strip("() ").upper()
    if not clean:
        return ""
    if clean == "LS":
        return "Load Sequential"
    if clean == "GS":
        return "Get Sequential"
    seen: list[str] = []
    for ch in clean:
        meaning = _PROCOPT_LETTERS.get(ch)
        if meaning and meaning not in seen:
            seen.append(meaning)
    return ", ".join(seen) if seen else clean


def _handle_ims_field(
    stmt: _MacroStmt,
    kw: dict[str, str],
    dbd_name: str,
    segm_name: str,
    segm_entry: dict[str, Any] | None,
    bag: _SymbolBag,
) -> None:
    name_parts = _parse_tuple_vals(kw.get("NAME", ""))
    if not name_parts:
        return
    fld_name = name_parts[0]
    is_seq = "SEQ" in name_parts[1:]
    is_unique = "U" in name_parts[1:] or (is_seq and "M" not in name_parts[1:])
    bytes_v = kw.get("BYTES", "")
    start_v = kw.get("START", "")
    ftype = kw.get("TYPE", "C").upper()
    ftype_desc = _IMS_FIELD_TYPES.get(ftype, ftype)
    sig = f"FIELD {stmt.operands}".strip()
    seq_note = (
        " · Unique sequence key"
        if is_seq and is_unique
        else (" · Non-unique sequence key" if is_seq else "")
    )
    summary = (
        f"IMS field {fld_name} in segment {segm_name or '?'}"
        + (f" (DBD {dbd_name})" if dbd_name else "")
        + f" · START={start_v or '?'}, BYTES={bytes_v or '?'}, {ftype_desc}{seq_note}."
    )
    bag.add(
        fld_name,
        "ims_field",
        stmt.line,
        signature=sig,
        summary=summary,
        attributes={
            "dbd": dbd_name,
            "segment": segm_name,
            "bytes": int(bytes_v) if bytes_v.isdigit() else bytes_v,
            "start": int(start_v) if start_v.isdigit() else start_v,
            "type": ftype,
            "typeDecoded": ftype_desc,
            "seq": is_seq,
            "unique": is_unique if is_seq else False,
        },
        overwrite=True,
    )
    _append_child(
        segm_entry,
        name=fld_name,
        kind="ims_field",
        line=stmt.line,
        signature=sig,
        summary=f"START={start_v} BYTES={bytes_v} {ftype_desc}{' (SEQ)' if is_seq else ''}",
    )


def _handle_ims_pcb(
    stmt: _MacroStmt, kw: dict[str, str], bag: _SymbolBag
) -> tuple[str, str, dict[str, Any] | None]:
    pcb_type = kw.get("TYPE", "DB").upper()
    dbdname = (kw.get("DBDNAME", "") or kw.get("NAME", "")).upper()
    pcbname = (stmt.label or kw.get("PCBNAME", "") or dbdname).upper()
    procopt = kw.get("PROCOPT", "").upper()
    decoded = _decode_ims_procopt(procopt)
    keylen = kw.get("KEYLEN", "")
    sig = f"{stmt.label + ' ' if stmt.label else ''}PCB {stmt.operands}".strip()
    summary = (
        f"IMS {pcb_type} PCB {pcbname}"
        + (f" for DBD {dbdname}" if dbdname and dbdname != pcbname else "")
        + (f" · PROCOPT={procopt}: {decoded}" if procopt else "")
        + (f" · KEYLEN={keylen}" if keylen else "")
        + "."
    )
    attrs = {
        "type": pcb_type,
        "dbdname": dbdname,
        "pcbname": pcbname,
        "procopt": procopt,
        "procoptDecoded": decoded,
        "keylen": int(keylen) if keylen.isdigit() else keylen,
    }
    entry: dict[str, Any] | None = None
    if pcbname:
        entry = bag.add(
            pcbname,
            "ims_pcb",
            stmt.line,
            signature=sig,
            summary=summary,
            attributes=attrs,
            overwrite=True,
        )
    if dbdname and dbdname != pcbname:
        bag.add(
            dbdname,
            "ims_pcb",
            stmt.line,
            signature=sig,
            summary=summary,
            attributes=attrs,
        )
    return pcbname, dbdname, entry


def _handle_ims_segm(
    stmt: _MacroStmt,
    kw: dict[str, str],
    dbd_name: str,
    prev_segm: dict[str, Any] | None,
    bag: _SymbolBag,
) -> tuple[str, dict[str, Any] | None]:
    if prev_segm is not None:
        prev_segm["endLine"] = stmt.line - 1
    segm_name = kw.get("NAME", "").upper() or stmt.label
    parent = kw.get("PARENT", "0").upper()
    bytes_v = kw.get("BYTES", "")
    if not segm_name:
        return "", None
    entry = bag.add(
        segm_name,
        "ims_segm",
        stmt.line,
        signature=f"SEGM {stmt.operands}".strip(),
        summary=f"IMS segment {segm_name} in DBD {dbd_name or '?'} · PARENT={parent}, BYTES={bytes_v or '?'}.",
        attributes={
            "dbd": dbd_name,
            "parent": parent,
            "bytes": int(bytes_v) if bytes_v.isdigit() else bytes_v,
            "ptr": kw.get("PTR", ""),
        },
        overwrite=True,
    )
    return segm_name, entry


def _handle_ims_senseg(
    stmt: _MacroStmt,
    kw: dict[str, str],
    pcb_name: str,
    pcb_dbd: str,
    pcb_entry: dict[str, Any] | None,
    bag: _SymbolBag,
) -> None:
    sname = kw.get("NAME", "").upper() or stmt.label
    if not sname:
        return
    parent = kw.get("PARENT", "0").upper()
    popt = kw.get("PROCOPT", "").upper()
    pdec = _decode_ims_procopt(popt)
    sig = f"SENSEG {stmt.operands}".strip()
    ssum = (
        f"IMS sensitive segment {sname} in PCB {pcb_name or pcb_dbd or '?'} · PARENT={parent}"
        + (f" · PROCOPT={popt}: {pdec}." if popt else ".")
    )
    bag.add(
        sname,
        "ims_senseg",
        stmt.line,
        signature=sig,
        summary=ssum,
        attributes={
            "pcb": pcb_name,
            "dbdname": pcb_dbd,
            "parent": parent,
            "procopt": popt,
            "procoptDecoded": pdec,
        },
    )
    _append_child(
        pcb_entry,
        name=sname,
        kind="ims_senseg",
        line=stmt.line,
        signature=sig,
        summary=f"PARENT={parent}" + (f" PROCOPT={popt} ({pdec})" if popt else ""),
    )


def _close_ims_gen(
    stmt: _MacroStmt,
    kw: dict[str, str],
    segm_entry: dict[str, Any] | None,
    pcb_entry: dict[str, Any] | None,
    bag: _SymbolBag,
) -> None:
    if segm_entry is not None and segm_entry["endLine"] is None:
        segm_entry["endLine"] = stmt.line
    if pcb_entry is not None and pcb_entry["endLine"] is None:
        pcb_entry["endLine"] = stmt.line
    psbname = kw.get("PSBNAME", "").upper()
    if stmt.op == "PSBGEN" and psbname:
        bag.add(
            psbname,
            "ims_psb",
            stmt.line,
            signature=f"PSBGEN {stmt.operands}".strip(),
            summary=f"IMS Program Specification Block {psbname} (LANG={kw.get('LANG', '')}).",
            attributes={"lang": kw.get("LANG", ""), "cmpat": kw.get("CMPAT", "")},
        )


def _extract_ims_symbols(
    lines: list[str], bag: _SymbolBag, _ctx: _IncludeContext
) -> None:
    dbd_name = ""
    segm_name = ""
    segm_entry: dict[str, Any] | None = None
    pcb_name = ""
    pcb_dbd = ""
    pcb_entry: dict[str, Any] | None = None
    for stmt in _iter_macro_statements(lines):
        kw = _parse_macro_kwargs(stmt.operands)
        if stmt.op == "DBD":
            dbd_name = (
                _parse_tuple_vals(kw["NAME"])[0] if kw.get("NAME") else stmt.label
            )
            access = kw.get("ACCESS", "")
            if dbd_name:
                bag.add(
                    dbd_name,
                    "ims_dbd",
                    stmt.line,
                    signature=f"DBD {stmt.operands}".strip(),
                    summary=f"IMS Database Definition (DBD) {dbd_name} · ACCESS={access or 'DL/I'}.",
                    attributes={"access": access},
                    overwrite=True,
                )
        elif stmt.op == "SEGM":
            segm_name, segm_entry = _handle_ims_segm(
                stmt, kw, dbd_name, segm_entry, bag
            )
        elif stmt.op == "FIELD":
            _handle_ims_field(stmt, kw, dbd_name, segm_name, segm_entry, bag)
        elif stmt.op == "PCB":
            if pcb_entry is not None:
                pcb_entry["endLine"] = stmt.line - 1
            pcb_name, pcb_dbd, pcb_entry = _handle_ims_pcb(stmt, kw, bag)
        elif stmt.op == "SENSEG":
            _handle_ims_senseg(stmt, kw, pcb_name, pcb_dbd, pcb_entry, bag)
        elif stmt.op in ("DBDGEN", "PSBGEN", "FINISH", "END"):
            _close_ims_gen(stmt, kw, segm_entry, pcb_entry, bag)


_CSD_CMD_START_RE = re.compile(
    r"^\s*(DEFINE|ALTER|DELETE|ADD|REMOVE|LIST|APPEND|COPY|INSTALL|EXPAND)\b",
    re.IGNORECASE,
)
_CSD_DEFINE_HEAD_RE = re.compile(
    r"^\s*DEFINE\s+([A-Z0-9]+)\s*\(\s*([^)\s]+)\s*\)(.*)$",
    re.IGNORECASE | re.DOTALL,
)
_CSD_ATTR_RE = re.compile(r"\b([A-Z][A-Z0-9]*)\s*\(([^)]*)\)", re.IGNORECASE)
_CSD_TYPE_ALIASES = {"TRANS": "TRANSACTION", "PROG": "PROGRAM"}


def _summarize_csd_define(
    rtype: str, name: str, group: str, attrs: dict[str, str]
) -> str:
    grp_txt = f" in group {group}" if group else ""
    if rtype == "TRANSACTION":
        pgm = attrs.get("program", "")
        return f"CICS Transaction {name}{grp_txt}" + (
            f" → invokes program {pgm}." if pgm else "."
        )
    if rtype == "PROGRAM":
        lang = attrs.get("language", "")
        st = attrs.get("status", "")
        extra = ", ".join(x for x in (lang, st) if x)
        return f"CICS Program {name}{grp_txt}" + (f" ({extra})." if extra else ".")
    if rtype == "FILE":
        dsn = attrs.get("dsname", "")
        return f"CICS File {name}{grp_txt}" + (f" → dataset {dsn}." if dsn else ".")
    desc = attrs.get("description", "")
    return f"CICS {rtype} {name}{grp_txt}" + (f" · {desc}." if desc else ".")


def _extract_csd_symbols(
    lines: list[str], bag: _SymbolBag, _ctx: _IncludeContext
) -> None:
    blocks: list[tuple[int, int, str]] = []
    cur_lines: list[str] = []
    start_ln = 0
    end_ln = 0
    for lineno, raw in enumerate(lines, 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("*"):
            continue
        if _CSD_CMD_START_RE.match(stripped):
            if cur_lines:
                blocks.append((start_ln, end_ln, " ".join(cur_lines)))
            cur_lines = [stripped]
            start_ln = lineno
            end_ln = lineno
        elif cur_lines:
            cur_lines.append(stripped)
            end_ln = lineno
    if cur_lines:
        blocks.append((start_ln, end_ln, " ".join(cur_lines)))
    for b_start, b_end, block_text in blocks:
        m = _CSD_DEFINE_HEAD_RE.match(block_text)
        if not m:
            continue
        raw_type = m.group(1).upper()
        rtype = _CSD_TYPE_ALIASES.get(raw_type, raw_type)
        name = m.group(2).strip().upper()
        kv = {
            am.group(1).lower(): _unquote(am.group(2).strip())
            for am in _CSD_ATTR_RE.finditer(m.group(3))
        }
        group = kv.get("group", "").upper()
        sig = f"DEFINE {rtype}({name})" + (f" GROUP({group})" if group else "")
        summary = _summarize_csd_define(rtype, name, group, kv)
        bag.add(
            name,
            "csd_define",
            b_start,
            end_line=b_end if b_end > b_start else None,
            signature=sig,
            summary=summary,
            attributes={"resourceType": rtype, **kv, "group": group},
            overwrite=True,
        )


# ============================================================================
# 7. REXX Extractor
# ============================================================================

_REXX_LABEL_STMT_RE = re.compile(
    r"^\s*([A-Z@#$!?_][A-Z0-9@#$!?_]{0,62})\s*:(?!=)\s*(.*)$",
    re.IGNORECASE,
)
_REXX_PROC_RE = re.compile(
    r"^\s*PROCEDURE(?:\s+EXPOSE\s+([A-Z0-9@#$!?_.\s]+))?\b",
    re.IGNORECASE,
)
_REXX_PREFIX_KW_RE = re.compile(
    r"^\s*(?:(?:IF|WHEN)\b.+?\bTHEN|THEN|ELSE|OTHERWISE)\s+(.+)$",
    re.IGNORECASE,
)
_REXX_ASSIGN_RE = re.compile(
    r"^\s*([A-Z@#$!?_][A-Z0-9@#$!?_.]*)\s*=(?!=)\s*(.+)$",
    re.IGNORECASE,
)
_REXX_DO_VAR_RE = re.compile(
    r"^\s*DO\s+([A-Z@#$!?_][A-Z0-9@#$!?_.]*)\s*=(?!=)\s*(.+)$",
    re.IGNORECASE,
)
_REXX_PARSE_RE = re.compile(
    r"^\s*PARSE\s+(?:(?:UPPER|LOWER|CASELESS)\s+)?"
    r"(?:ARG|PULL|EXTERNAL|SOURCE|VERSION|LINEIN|VAR\s+\S+|VALUE\s+.+?\s+WITH)\s+(.+)$",
    re.IGNORECASE,
)
_REXX_SHORT_PARSE_RE = re.compile(
    r"^\s*(?:ARG|PULL)\s+(.+)$",
    re.IGNORECASE,
)
_REXX_EXECIO_STEM_RE = re.compile(
    r"\bEXECIO\b.*\bSTEM\s+['\"]?([A-Z@#$!?_][A-Z0-9@#$!?_.]*)['\"]?",
    re.IGNORECASE,
)
_REXX_NON_LHS = frozenset(
    {
        "IF",
        "THEN",
        "ELSE",
        "WHEN",
        "OTHERWISE",
        "SELECT",
        "DO",
        "END",
        "SAY",
        "CALL",
        "RETURN",
        "EXIT",
        "SIGNAL",
        "PARSE",
        "ARG",
        "PULL",
        "PUSH",
        "QUEUE",
        "ADDRESS",
        "NUMERIC",
        "TRACE",
        "INTERPRET",
        "DROP",
        "NOP",
        "ITERATE",
        "LEAVE",
        "PROCEDURE",
        "EXPOSE",
    }
)


def _strip_rexx_comments_keep_lines(lines: list[str]) -> list[str]:
    """Strip nested ``/* ... */`` and ``--`` comments outside quotes, keeping lines."""
    cleaned: list[str] = []
    depth = 0
    for raw in lines:
        buf: list[str] = []
        quote: str | None = None
        i = 0
        n = len(raw)
        while i < n:
            ch = raw[i]
            nxt = raw[i + 1] if i + 1 < n else ""
            if depth > 0:
                if ch == "/" and nxt == "*":
                    depth += 1
                    buf.append("  ")
                    i += 2
                    continue
                if ch == "*" and nxt == "/":
                    depth -= 1
                    buf.append("  ")
                    i += 2
                    continue
                buf.append(" ")
            elif quote is not None:
                buf.append(ch)
                if ch == quote:
                    quote = None
            elif ch in ("'", '"'):
                quote = ch
                buf.append(ch)
            elif ch == "/" and nxt == "*":
                depth += 1
                buf.append("  ")
                i += 2
                continue
            elif ch == "-" and nxt == "-":
                break
            else:
                buf.append(ch)
            i += 1
        cleaned.append("".join(buf))
    return cleaned


def _split_rexx_clauses(line: str) -> list[str]:
    clauses: list[str] = []
    cur: list[str] = []
    quote: str | None = None
    for ch in line:
        if quote is not None:
            cur.append(ch)
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
            cur.append(ch)
        elif ch == ";":
            piece = "".join(cur).strip()
            if piece:
                clauses.append(piece)
            cur.clear()
        else:
            cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        clauses.append(tail)
    return clauses


def _add_rexx_var(
    bag: _SymbolBag,
    raw_name: str,
    line: int,
    origin: str,
    expr: str,
    routine: str,
) -> None:
    up = raw_name.strip().upper()
    if not up or up == "." or up.rstrip(".") in _REXX_NON_LHS:
        return
    sig = f"{up} = {expr[:80]}".strip() if expr else f"{origin} {up}"
    summary = (
        f"REXX {'compound/stem ' if '.' in up else ''}variable {up}"
        + (f" ({origin})" if origin != "assignment" else "")
        + (f" in {routine}" if routine else "")
        + (f" · {expr[:60]}" if expr else "")
        + "."
    )
    attrs = {"origin": origin, "routine": routine, "expression": expr[:80]}
    bag.add(up, "rexx_var", line, signature=sig, summary=summary, attributes=attrs)
    if "." in up:
        stem_base = up.split(".", 1)[0]
        if stem_base and stem_base not in _REXX_NON_LHS:
            bag.add(
                stem_base,
                "rexx_var",
                line,
                signature=f"{stem_base}.",
                summary=f"REXX stem array {stem_base}. (assigned via {up}).",
                attributes={"origin": origin, "routine": routine, "stem": True},
            )


def _scan_rexx_clause_vars(
    clause: str, lineno: int, routine: str, bag: _SymbolBag
) -> None:
    inner = clause
    while True:
        m_pre = _REXX_PREFIX_KW_RE.match(inner)
        if not m_pre:
            break
        inner = m_pre.group(1)
    m_do = _REXX_DO_VAR_RE.match(inner)
    if m_do:
        _add_rexx_var(bag, m_do.group(1), lineno, "DO", m_do.group(2).strip(), routine)
        return
    m_parse = _REXX_PARSE_RE.match(inner) or _REXX_SHORT_PARSE_RE.match(inner)
    if m_parse:
        masked = re.sub(r"'[^']*'|\"[^\"]*\"", " ", m_parse.group(1))
        for tok in re.findall(r"[A-Z@#$!?_][A-Z0-9@#$!?_.]*", masked, re.I):
            _add_rexx_var(bag, tok, lineno, "PARSE", "", routine)
        return
    m_stem = _REXX_EXECIO_STEM_RE.search(inner)
    if m_stem:
        _add_rexx_var(bag, m_stem.group(1), lineno, "EXECIO STEM", "", routine)
    m_asgn = _REXX_ASSIGN_RE.match(inner)
    if m_asgn and m_asgn.group(1).upper().rstrip(".") not in _REXX_NON_LHS:
        _add_rexx_var(
            bag, m_asgn.group(1), lineno, "assignment", m_asgn.group(2).strip(), routine
        )


def _apply_rexx_proc_header(proc_entry: dict[str, Any], m_proc: re.Match[str]) -> None:
    exposed = [v.strip().upper() for v in (m_proc.group(1) or "").split() if v.strip()]
    lbl = proc_entry["name"]
    proc_entry["attributes"]["procedure"] = True
    proc_entry["attributes"]["expose"] = exposed
    proc_entry["signature"] = (
        f"{lbl}: PROCEDURE EXPOSE {' '.join(exposed)}"
        if exposed
        else f"{lbl}: PROCEDURE"
    )
    proc_entry["summary"] = (
        f"REXX internal procedure {lbl} exposing {', '.join(exposed)}."
        if exposed
        else f"REXX internal procedure {lbl} (isolated local variable scope)."
    )


def _extract_rexx_symbols(
    lines: list[str], bag: _SymbolBag, _ctx: _IncludeContext
) -> None:
    cleaned = _strip_rexx_comments_keep_lines(lines)
    cur_proc: dict[str, Any] | None = None
    await_proc_kw = False
    routine = ""
    for lineno, line in enumerate(cleaned, 1):
        for clause in _split_rexx_clauses(line):
            m_lbl = _REXX_LABEL_STMT_RE.match(clause)
            if m_lbl:
                if (
                    cur_proc is not None
                    and cur_proc["endLine"] is None
                    and lineno > int(cur_proc["line"])
                ):
                    cur_proc["endLine"] = lineno - 1
                lbl = m_lbl.group(1).upper()
                routine = lbl
                cur_proc = bag.add(
                    lbl,
                    "rexx_proc",
                    lineno,
                    signature=f"{lbl}:",
                    summary=f"REXX routine / label {lbl} (shared caller variable scope).",
                    attributes={"procedure": False, "expose": []},
                    overwrite=True,
                )
                tail = m_lbl.group(2).strip()
                if not tail:
                    await_proc_kw = True
                    continue
                m_proc = _REXX_PROC_RE.match(tail)
                if m_proc and cur_proc is not None:
                    _apply_rexx_proc_header(cur_proc, m_proc)
                    await_proc_kw = False
                    continue
                await_proc_kw = False
                _scan_rexx_clause_vars(tail, lineno, routine, bag)
                continue
            if await_proc_kw and cur_proc is not None:
                await_proc_kw = False
                m_proc = _REXX_PROC_RE.match(clause)
                if m_proc:
                    _apply_rexx_proc_header(cur_proc, m_proc)
                    continue
            if (
                re.match(r"^\s*(?:RETURN|EXIT)\b", clause, re.I)
                and cur_proc is not None
            ):
                cur_proc["endLine"] = lineno
            _scan_rexx_clause_vars(clause, lineno, routine, bag)


# ============================================================================
# Public Entry Point
# ============================================================================

_EXTRACTORS: dict[str, Callable[[list[str], _SymbolBag, _IncludeContext], None]] = {
    "jcl": _extract_jcl_symbols,
    "pli": _extract_pli_symbols,
    "asm": _extract_asm_symbols,
    "sql": _extract_sql_symbols,
    "bms": _extract_bms_symbols,
    "mfs": _extract_mfs_symbols,
    "ims": _extract_ims_symbols,
    "csd": _extract_csd_symbols,
    "rexx": _extract_rexx_symbols,
}


def extract_non_cobol_symbols(
    text: str | list[str],
    language: str,
    rel_path: str = "",
    repo: Path | None = None,
    *,
    file_kind: str = "",
    graph: dict[str, Any] | None = None,
    exclude_dirs: tuple[Path, ...] = (),
    max_symbols: int | None = None,
) -> dict[str, Any]:
    """Extract hover symbol definitions for non-COBOL mainframe source files.

    Returns ``{"symbols": dict[str, dict], "included": list[str], "truncated": bool}``
    where each entry in ``symbols[UPPER_NAME]`` has exact keys ``name``, ``kind``,
    ``line``, ``endLine``, ``source``, ``signature``, ``summary``, ``attributes``,
    and ``children``.
    """
    lines = split_source_lines(text) if isinstance(text, str) else list(text)
    cap = MAX_DATA_SYMBOLS if max_symbols is None else max(0, max_symbols)
    bag = _SymbolBag(source_path=rel_path, cap=cap)
    family = _classify_family(language, file_kind, rel_path, lines)
    extractor = _EXTRACTORS.get(family)
    if extractor is not None and cap > 0:
        ctx = _IncludeContext(
            repo=repo,
            rel_path=rel_path,
            graph=graph,
            exclude_dirs=exclude_dirs,
            depth=0,
        )
        extractor(lines, bag, ctx)
    return {
        "symbols": bag.symbols,
        "included": bag.included,
        "truncated": bag.truncated,
    }
