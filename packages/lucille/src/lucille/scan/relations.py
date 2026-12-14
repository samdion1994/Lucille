"""Derived dataflow relations between datasets, VSAM files, DB2 tables and IMS
databases/segments, stored in the scan database (schema version 12).

After ``files`` and ``connections`` are written, :func:`write_relations` derives
directed ``source -> target`` dataflow edges in ``data_relations``, recording
which program, job and step mediate each edge:

- **Batch JCL steps running a program** (COBOL, PL/I, assembler, REXX): joins
  the step's input datasets/VSAMs, DB2 tables, IMS segments and CICS files
  (including those of called subprograms) to its output datasets/VSAMs, DB2
  tables, IMS segments and CICS files.
- **Batch JCL utility steps** (``SORT``/``DFSORT``/``SYNCSORT``, ``ICETOOL``,
  ``IDCAMS REPRO``/``BLDINDEX``, ``IEBGENER``/``ICEGENER``, ``IEBCOPY``,
  ``ADRDSSU``, ``DSNUTILB``, ``DSNTIAUL``, ...): connects input DDs and
  control-card inputs to output DDs and control-card outputs, skipping
  library/control/scratch DDs and ``IEFBR14``.
- **Intra-job temporary datasets** (``&&TEMP`` or ``DISP=(NEW,PASS)`` scratch):
  chained within a job so ``A -> &&WORK -> B`` becomes a direct ``A -> B``
  relation annotated with ``via_temp``.
- **Program-level flows** (online CICS/IMS programs or standalone programs
  without JCL): maps reads of DB2 tables, IMS segments, CICS files and literal
  DSNs to writes of the same.
- **Definition relations**: DB2 ``CREATE VIEW`` / ``ALIAS`` (base table ->
  view/alias) and IDCAMS ``DEFINE AIX ... RELATE`` (base cluster -> AIX).

:func:`query_lineage` and :func:`lineage_from_relations` walk multi-hop
predecessors (upstream) and successors (downstream) with cycle protection.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict, deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from lucille.jcl import api as jcl_api
from lucille.scan.model import (
    CALLS,
    COBOL_DATASET_READS,
    COBOL_DATASET_WRITES,
    CREATES_DATASET,
    DEPENDS_ON_DATASET,
    EXECUTES,
    FILE_IO_MANIFEST,
    INCLUDES,
    NAMES_DATASET,
    READS_FILE,
    READS_TABLE,
    SORTS_FILE,
    SYSTEM,
    USES_IMS_SEGMENT,
    USES_VIEW,
    WRITES_FILE,
    WRITES_TABLE,
)

#: Canonical store kinds stored in ``data_relations.source_kind`` / ``target_kind``.
STORE_DATASET = "dataset"
STORE_VSAM = "vsam"
STORE_DB2 = "db2_table"
STORE_IMS_SEGMENT = "ims_segment"
STORE_IMS_DB = "ims_db"
STORE_CICS_FILE = "cics_file"
STORE_KINDS = (
    STORE_DATASET,
    STORE_VSAM,
    STORE_DB2,
    STORE_IMS_SEGMENT,
    STORE_IMS_DB,
    STORE_CICS_FILE,
)

#: Values of ``data_relations.via``.
VIA_BATCH_PROGRAM = "batch_program"
VIA_JCL_UTILITY = "jcl_utility"
VIA_PROGRAM = "program"
VIA_COBOL_SORT = "cobol_sort"
VIA_DDL_VIEW = "ddl_view"
VIA_IDCAMS_AIX = "idcams_aix"

#: Cap on emitted edges per step/program to prevent degenerate Cartesian blowups.
MAX_STEP_EDGES = 200
#: Cap on origins propagated through one intra-job temporary dataset.
MAX_TEMP_ORIGINS = 40

SCHEMA = """
CREATE TABLE data_relations (
    id INTEGER PRIMARY KEY,
    source_name TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    target_name TEXT NOT NULL,
    target_kind TEXT NOT NULL,
    program TEXT NOT NULL DEFAULT '',
    program_file_id INTEGER REFERENCES files(id),
    job TEXT NOT NULL DEFAULT '',
    job_file_id INTEGER REFERENCES files(id),
    step TEXT NOT NULL DEFAULT '',
    via TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0.8,
    detail_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX ix_data_relations_source ON data_relations(source_name, source_kind);
CREATE INDEX ix_data_relations_target ON data_relations(target_name, target_kind);
CREATE INDEX ix_data_relations_program ON data_relations(program_file_id);
CREATE INDEX ix_data_relations_job ON data_relations(job_file_id);
"""

_SKIP_DDS = frozenset(
    {
        "STEPLIB",
        "JOBLIB",
        "SYSIN",
        "SYSTSIN",
        "SYSPROC",
        "SYSEXEC",
        "SYMNAMES",
        "SYSLIB",
        "SYSLMOD",
        "SYSLIN",
        "SYSPUNCH",
        "SYSPRINT",
        "SYSOUT",
        "SYSUDUMP",
        "SYSABEND",
        "CEEDUMP",
        "SYSABOUT",
        "SYSTSPRT",
        "DFSRESLB",
        "DFSVSAMP",
        "IMS",
        "PROCLIB",
        "IMSACB",
        "IEFRDER",
        "DFSPRINT",
        "DFSURWF1",
        "DFSURWF2",
        "DFSURWF3",
        "DFSURIDX",
        "SORTMSG",
        "SYSMOUT",
        "TOOLMSG",
        "DFSMSG",
        "TOOLIN",
        "SORTCNTL",
        "SORTDIAG",
        "SYSUT3",
        "SYSUT4",
    }
)
_SORT_WORK_DD = re.compile(r"^(?:SORTWK\d*|SW\d+WK\d+)$")
_VSAM_WORDS = frozenset({"VSAM", "KSDS", "ESDS", "RRDS", "LDS", "AIX"})
_VSAM_ORGS = frozenset({"INDEXED", "RELATIVE"})
_SKIP_UTILITIES = frozenset(
    {
        "IEFBR14",
        "IEWL",
        "HEWL",
        "IEWBLINK",
        "HEWLH096",
        "IEWLF440",
        "IGYCRCTL",
        "IKFCBL00",
        "IEL1CL",
        "IBMZPLI",
        "ASMA90",
        "IEV90",
        "CCNDRVR",
    }
)
_PROGRAM_KINDS = frozenset({"program", "exec"})
_DELETE_SQL_VERBS = frozenset({"DELETE", "TRUNCATE"})
_DLI_READ = frozenset({"GU", "GHU", "GN", "GHN", "GNP", "GHNP"})
_DLI_WRITE = frozenset({"ISRT", "REPL"})
_EXPANSION_FAILED = "PROC expansion failed"


@dataclass(frozen=True)
class DataRelation:
    """One directed dataflow edge between two data stores."""

    source_name: str
    source_kind: str
    target_name: str
    target_kind: str
    program: str = ""
    program_file_id: int | None = None
    job: str = ""
    job_file_id: int | None = None
    step: str = ""
    via: str = ""
    confidence: float = 0.8
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LineageNode:
    """One predecessor or successor store reached at *depth* hops."""

    name: str
    kind: str
    depth: int


@dataclass(frozen=True)
class StoreLineage:
    """Multi-hop upstream and downstream lineage for one data store."""

    store: tuple[str, str]
    predecessors: list[LineageNode]
    successors: list[LineageNode]
    upstream_edges: list[DataRelation]
    downstream_edges: list[DataRelation]
    cycles: list[tuple[str, str]]


@dataclass(frozen=True)
class RelationFile:
    """Minimal file record needed to derive dataflow relations."""

    id: int
    path: str
    language: str
    kind: str
    name: str
    error: str = ""
    defines: dict[str, list[str]] = field(default_factory=dict)
    traits: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RelationConn:
    """Minimal connection record needed to derive dataflow relations."""

    source_file_id: int
    source_name: str
    source_kind: str
    type: str
    target_name: str
    target_kind: str
    target_file_id: int | None
    resolution: str
    line: int | None
    detail: dict[str, Any] = field(default_factory=dict)
    derived: bool = False


@dataclass(frozen=True)
class _StoreRef:
    name: str
    kind: str
    dd: str = ""
    fd: str = ""
    cics_file: str = ""
    dbd: str = ""
    via_temp: str = ""
    origin_step: str = ""
    origin_program: str = ""
    written_by: str = ""


def _parse_json_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _clean_dataset(name: str) -> str | None:
    """Base dataset name (GDG generation stripped); None for blank, temporary,
    NULLFILE or PDS member ``LIB(MEM)``."""
    raw = name.strip().upper()
    if not raw or raw == "NULLFILE" or raw.startswith("&"):
        return None
    base = jcl_api.dataset_key(raw)
    if not base or base.startswith("&") or base.endswith(")"):
        return None
    return base


def _is_temp_dsn(name: str, detail: dict[str, Any]) -> bool:
    raw = name.strip().upper()
    return raw.startswith("&") or bool(detail.get("temporary"))


def _is_skip_dd(ddname: str) -> bool:
    dd = ddname.strip().upper()
    return bool(dd) and (dd in _SKIP_DDS or bool(_SORT_WORK_DD.match(dd)))


def _is_new_delete_only(detail: dict[str, Any]) -> bool:
    """True for a ``DISP=(NEW,DELETE)`` DD that dies at the end of its step."""
    raw = detail.get("disp")
    if not raw and not detail.get("disp_defaulted"):
        return False
    disp = jcl_api.effective_disposition(
        raw or None, temporary=bool(detail.get("temporary"))
    )
    return disp.status == "NEW" and disp.normal == "DELETE"


def _is_delete_only_dd(detail: dict[str, Any]) -> bool:
    """True for ``DISP=(MOD,DELETE)`` clean-up DDs (not loaded by a utility)."""
    if detail.get("written_by"):
        return False
    disp = jcl_api.parse_disposition(detail.get("disp"))
    return disp.status == "MOD" and (disp.normal or "").upper() == "DELETE"


def _hands_control(detail: dict[str, Any]) -> bool:
    return str(detail.get("cics_command") or "").upper() == "XCTL"


def _has_vsam_word(dsn: str) -> bool:
    parts = dsn.upper().split(".")
    return any(part in _VSAM_WORDS for part in parts)


def _load_snapshot(
    con: sqlite3.Connection,
) -> tuple[
    dict[int, RelationFile], list[RelationConn], dict[int, set[tuple[str, str]]]
]:
    cols = {row[1] for row in con.execute("PRAGMA table_info(files)")}
    defines_col = "defines_json" if "defines_json" in cols else "NULL"
    traits_col = "traits_json" if "traits_json" in cols else "NULL"
    files: dict[int, RelationFile] = {}
    for row in con.execute(
        f"SELECT id, path, language, kind, name, error, {defines_col}, {traits_col}"
        " FROM files ORDER BY id"
    ):
        defines_raw = _parse_json_dict(row[6])
        defines = {
            str(k): [str(v) for v in vals]
            for k, vals in defines_raw.items()
            if isinstance(vals, list)
        }
        files[row[0]] = RelationFile(
            row[0],
            row[1],
            row[2],
            row[3],
            row[4],
            row[5] or "",
            defines,
            _parse_json_dict(row[7]),
        )
    conns = [
        RelationConn(
            row[0],
            row[1],
            row[2],
            row[3],
            row[4],
            row[5],
            row[6],
            row[7],
            row[8],
            _parse_json_dict(row[9]),
            bool(row[10]),
        )
        for row in con.execute(
            "SELECT source_file_id, source_name, source_kind, type, target_name,"
            " target_kind, target_file_id, resolution, line, detail_json, derived"
            " FROM connections ORDER BY id"
        )
    ]
    field_pairs = _load_field_flow_pairs(con)
    return files, conns, field_pairs


def _load_field_flow_pairs(
    con: sqlite3.Connection,
) -> dict[int, set[tuple[str, str]]]:
    """Optional field-flow store/FD pairs per file_id if ``field_flows`` exists."""
    exists = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'field_flows'"
    ).fetchone()
    if exists is None:
        return {}
    pairs: dict[int, set[tuple[str, str]]] = defaultdict(set)
    for file_id, src, dst in con.execute(
        "SELECT DISTINCT file_id, source, target FROM field_flows"
        " WHERE source != '' AND target != '' AND source != target"
    ):
        pairs[int(file_id)].add((str(src).upper(), str(dst).upper()))
    return pairs


class _Context:
    """Indices over one scan snapshot used to derive dataflow relations."""

    def __init__(
        self,
        files: dict[int, RelationFile],
        conns: list[RelationConn],
        field_pairs: dict[int, set[tuple[str, str]]],
    ) -> None:
        self.files = files
        self.conns = conns
        self.field_pairs = field_pairs
        self.cics_to_dsn = _build_cics_map(conns)
        self.vsam_dsns = _build_vsam_set(conns, self.cics_to_dsn)
        self.table_canon = _build_table_canonical(files)
        self.segment_dbd = _build_segment_dbd(files, conns)
        self.calls = _build_call_graph(files, conns)
        self.transactions = _build_transactions(conns)
        self.run_procs = _build_run_procs(files, conns)
        self.cobol_sorts = _build_cobol_sorts(conns)
        self.prog_io = _build_program_non_jcl_io(self)
        self.step_cobol_io = _build_step_cobol_io(self)

    def dataset_kind(self, dsn: str) -> str:
        return STORE_VSAM if dsn in self.vsam_dsns else STORE_DATASET

    def canonical_table(self, name: str) -> str:
        upper = name.strip().upper()
        return self.table_canon.get(upper, upper)

    def callees_of(self, start_ids: Iterable[int]) -> set[int]:
        seen = set(start_ids)
        todo = list(start_ids)
        while todo:
            cur = todo.pop()
            for nxt in self.calls.get(cur, ()):
                if nxt not in seen:
                    seen.add(nxt)
                    todo.append(nxt)
        return seen

    def has_field_evidence(
        self, prog_ids: Iterable[int], src: _StoreRef, dst: _StoreRef
    ) -> bool:
        src_keys = {k for k in (src.fd, src.name) if k}
        dst_keys = {k for k in (dst.fd, dst.name) if k}
        for pid in prog_ids:
            pairs = self.field_pairs.get(pid)
            if not pairs:
                continue
            for sk in src_keys:
                for dk in dst_keys:
                    if (sk, dk) in pairs:
                        return True
        return False


def _build_cics_map(conns: list[RelationConn]) -> dict[str, str]:
    out: dict[str, str] = {}
    for c in conns:
        if (
            c.source_kind == "cics_file"
            and c.type == DEPENDS_ON_DATASET
            and c.detail.get("definition") == "CSD"
        ):
            dsn = _clean_dataset(c.target_name)
            if dsn:
                out.setdefault(c.source_name.strip().upper(), dsn)
    return out


def _manifest_vsam_fds(conns: list[RelationConn]) -> set[tuple[int, str]]:
    found: set[tuple[int, str]] = set()
    for c in conns:
        if c.type != FILE_IO_MANIFEST:
            continue
        files_map = c.detail.get("files")
        if not isinstance(files_map, dict):
            continue
        for fd_name, entry in files_map.items():
            defn = entry.get("definition") if isinstance(entry, dict) else None
            if not isinstance(defn, dict):
                continue
            org = str(defn.get("organization") or "").upper()
            phys = str(defn.get("physical_name") or "").upper()
            if org in _VSAM_ORGS or phys.startswith(("AS-", "VS-")):
                found.add((c.source_file_id, str(fd_name).upper()))
    return found


def _build_vsam_set(conns: list[RelationConn], cics_to_dsn: dict[str, str]) -> set[str]:
    vsam: set[str] = set(cics_to_dsn.values())
    vsam_fds = _manifest_vsam_fds(conns)
    for c in conns:
        if c.target_kind != "dataset":
            continue
        dsn = _clean_dataset(c.target_name)
        if not dsn:
            continue
        if _has_vsam_word(dsn):
            vsam.add(dsn)
        if c.type == NAMES_DATASET:
            cmd = str(c.detail.get("command") or "").upper()
            if any(
                k in cmd
                for k in ("DEFINE CLUSTER", "DEFINE AIX", "DEFINE ALTERNATEINDEX")
            ):
                vsam.add(dsn)
                rel = _clean_dataset(str(c.detail.get("relate") or ""))
                if rel:
                    vsam.add(rel)
        elif c.type in (COBOL_DATASET_READS, COBOL_DATASET_WRITES):
            fd = str(c.detail.get("cobol_file_name") or "").upper()
            if (c.source_file_id, fd) in vsam_fds:
                vsam.add(dsn)
    return vsam


def _build_table_canonical(files: dict[int, RelationFile]) -> dict[str, str]:
    by_last: dict[str, set[str]] = defaultdict(set)
    for info in files.values():
        for kind in ("table", "view"):
            for name in info.defines.get(kind, ()):
                upper = name.strip().upper()
                if "." in upper:
                    by_last[upper.rsplit(".", 1)[1]].add(upper)
    return {last: next(iter(full)) for last, full in by_last.items() if len(full) == 1}


def _build_segment_dbd(
    files: dict[int, RelationFile], conns: list[RelationConn]
) -> dict[str, str]:
    out: dict[str, str] = {}
    for info in files.values():
        dbds = info.defines.get("dbd", ())
        if len(dbds) == 1:
            dbd = dbds[0].upper()
            for seg in info.defines.get("ims_segment", ()):
                out.setdefault(seg.upper(), dbd)
    for c in conns:
        if c.type == USES_IMS_SEGMENT and c.detail.get("dbd"):
            out.setdefault(c.target_name.upper(), str(c.detail["dbd"]).upper())
    return out


def _build_call_graph(
    files: dict[int, RelationFile], conns: list[RelationConn]
) -> dict[int, set[int]]:
    calls: dict[int, set[int]] = defaultdict(set)
    for c in conns:
        if (
            c.type == CALLS
            and c.target_file_id is not None
            and c.target_file_id != c.source_file_id
            and not _hands_control(c.detail)
        ):
            tgt = files.get(c.target_file_id)
            if tgt and tgt.kind in _PROGRAM_KINDS:
                calls[c.source_file_id].add(c.target_file_id)
    return calls


def _build_transactions(conns: list[RelationConn]) -> dict[int, list[str]]:
    found: dict[int, list[str]] = defaultdict(list)
    for c in conns:
        if (
            c.type == EXECUTES
            and c.source_kind == "transaction"
            and c.target_file_id is not None
        ):
            name = c.source_name.strip().upper()
            if name and name not in found[c.target_file_id]:
                found[c.target_file_id].append(name)
    return found


def _build_run_procs(
    files: dict[int, RelationFile], conns: list[RelationConn]
) -> set[int]:
    edges: dict[int, set[int]] = defaultdict(set)
    for c in conns:
        if (
            c.type == INCLUDES
            and not c.detail.get("include_member")
            and c.target_file_id is not None
            and files.get(
                c.target_file_id, RelationFile(0, "", "", "", "", "", {}, {})
            ).kind
            == "proc"
        ):
            edges[c.source_file_id].add(c.target_file_id)
    seen: set[int] = set()
    todo = [
        fid
        for fid, info in files.items()
        if info.kind == "job" and not info.error.startswith(_EXPANSION_FAILED)
    ]
    while todo:
        cur = todo.pop()
        for nxt in edges.get(cur, ()):
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    return seen


def _build_cobol_sorts(
    conns: list[RelationConn],
) -> dict[int, list[tuple[set[str], set[str]]]]:
    out: dict[int, list[tuple[set[str], set[str]]]] = defaultdict(list)
    for c in conns:
        if c.type != SORTS_FILE:
            continue
        using = {str(x).upper() for x in (c.detail.get("using_files") or ()) if x}
        giving = {str(x).upper() for x in (c.detail.get("giving_files") or ()) if x}
        if using and giving:
            out[c.source_file_id].append((using, giving))
    return out


def _dli_directions(detail: dict[str, Any]) -> tuple[bool, bool]:
    """``(reads, writes)`` for a ``uses_ims_segment`` connection."""
    code = str(detail.get("dli_function_code") or "").upper()
    parts = [p for p in code.split("/") if p]
    if parts:
        reads = any(p in _DLI_READ for p in parts)
        writes = any(p in _DLI_WRITE for p in parts)
        if reads or writes:
            return reads, writes
        if all(p == "DLET" for p in parts):
            return False, False
    cat = str(detail.get("dli_function_category") or "").lower()
    if cat == "read":
        return True, False
    if cat in ("write", "update"):
        return False, True
    if cat == "delete":
        return False, False
    return True, True


def _sql_is_write_output(detail: dict[str, Any]) -> bool:
    verb = str(detail.get("write_verb") or "").upper()
    if not verb:
        verb = str(detail.get("statement_type") or "").split("_")[0].upper()
    return verb not in _DELETE_SQL_VERBS


def _cics_store(ctx: _Context, target_name: str) -> _StoreRef:
    cics_name = target_name.strip().upper()
    dsn = ctx.cics_to_dsn.get(cics_name)
    if dsn:
        return _StoreRef(dsn, ctx.dataset_kind(dsn), cics_file=cics_name)
    return _StoreRef(cics_name, STORE_CICS_FILE, cics_file=cics_name)


def _program_conn_io(
    ctx: _Context, c: RelationConn
) -> tuple[list[_StoreRef], list[_StoreRef]]:
    """Inputs and outputs contributed by one non-JCL connection of a program."""
    if c.resolution == SYSTEM:
        return [], []
    if c.type in (READS_TABLE, USES_VIEW) and c.target_kind in ("table", "view"):
        return [_StoreRef(ctx.canonical_table(c.target_name), STORE_DB2)], []
    if c.type == WRITES_TABLE and c.target_kind == "table":
        if _sql_is_write_output(c.detail):
            return [], [_StoreRef(ctx.canonical_table(c.target_name), STORE_DB2)]
        return [], []
    if c.type == USES_IMS_SEGMENT and c.target_kind == "ims_segment":
        seg = c.target_name.strip().upper()
        dbd = str(c.detail.get("dbd") or ctx.segment_dbd.get(seg, "")).upper()
        ref = _StoreRef(seg, STORE_IMS_SEGMENT, dbd=dbd)
        reads, writes = _dli_directions(c.detail)
        return ([ref] if reads else []), ([ref] if writes else [])
    if c.target_kind == "cics_file" and c.type in (READS_FILE, WRITES_FILE):
        if str(c.detail.get("cics_command") or "").upper() == "DELETE":
            return [], []
        ref = _cics_store(ctx, c.target_name)
        return ([ref], []) if c.type == READS_FILE else ([], [ref])
    if (
        c.type in (COBOL_DATASET_READS, COBOL_DATASET_WRITES)
        and c.detail.get("resolution_method") == "literal_dsn"
    ):
        dsn = _clean_dataset(c.target_name)
        if dsn:
            fd = str(c.detail.get("cobol_file_name") or "").upper()
            ref = _StoreRef(dsn, ctx.dataset_kind(dsn), fd=fd)
            return ([ref], []) if c.type == COBOL_DATASET_READS else ([], [ref])
    return [], []


def _build_program_non_jcl_io(
    ctx: _Context,
) -> dict[int, tuple[list[_StoreRef], list[_StoreRef]]]:
    io: dict[int, tuple[list[_StoreRef], list[_StoreRef]]] = defaultdict(
        lambda: ([], [])
    )
    for c in ctx.conns:
        info = ctx.files.get(c.source_file_id)
        if info is None or info.kind not in _PROGRAM_KINDS:
            continue
        ins, outs = _program_conn_io(ctx, c)
        if ins:
            io[c.source_file_id][0].extend(ins)
        if outs:
            io[c.source_file_id][1].extend(outs)
    return io


def _build_step_cobol_io(
    ctx: _Context,
) -> dict[tuple[str, str, str], tuple[list[_StoreRef], list[_StoreRef], set[str]]]:
    """``(jcl_path, job, step)`` -> ``(inputs, outputs, bound_dds)`` from derived
    ``COBOL_DATASET_READS`` / ``COBOL_DATASET_WRITES`` rows."""
    out: dict[
        tuple[str, str, str], tuple[list[_StoreRef], list[_StoreRef], set[str]]
    ] = defaultdict(lambda: ([], [], set()))
    for c in ctx.conns:
        if c.type not in (COBOL_DATASET_READS, COBOL_DATASET_WRITES) or not c.derived:
            continue
        jcl_path = str(c.detail.get("jcl_file") or "")
        if not jcl_path or c.detail.get("scratch"):
            continue
        dsn = _clean_dataset(c.target_name)
        if not dsn:
            continue
        job = str(c.detail.get("job") or "")
        step = str(c.detail.get("step") or "")
        dd = str(c.detail.get("dd_name") or "").upper()
        fd = str(c.detail.get("cobol_file_name") or "").upper()
        if _is_skip_dd(dd):
            continue
        ref = _StoreRef(dsn, ctx.dataset_kind(dsn), dd=dd, fd=fd)
        ins, outs, dds = out[(jcl_path, job, step)]
        if dd:
            dds.add(dd)
        if c.type == COBOL_DATASET_READS:
            ins.append(ref)
        else:
            outs.append(ref)
    return out


@dataclass
class _StepSpec:
    name: str
    order: int
    app_prog_ids: list[int] = field(default_factory=list)
    program: str = ""
    program_file_id: int | None = None
    prog_rank: int = 99
    dd_conns: list[RelationConn] = field(default_factory=list)


def _collect_job_steps(
    ctx: _Context,
) -> dict[tuple[int, str], list[_StepSpec]]:
    """Group JCL connections by ``(file_id, job_name)`` into ordered steps."""
    by_job: dict[tuple[int, str], dict[str, _StepSpec]] = defaultdict(dict)
    for c in ctx.conns:
        info = ctx.files.get(c.source_file_id)
        if info is None or info.language != "jcl":
            continue
        if info.kind == "proc" and info.id in ctx.run_procs:
            continue
        if c.source_kind not in ("job", "proc"):
            continue
        if c.detail.get("heuristic") or c.detail.get("definition") == "CSD":
            continue
        step_name = str(c.detail.get("step") or "")
        if not step_name:
            continue
        job_key = (info.id, c.source_name.strip().upper())
        steps = by_job[job_key]
        spec = steps.get(step_name)
        if spec is None:
            spec = _StepSpec(step_name, len(steps) + 1)
            steps[step_name] = spec
        _record_step_conn(ctx, spec, c)
    return {
        k: sorted(v.values(), key=lambda s: s.order) for k, v in sorted(by_job.items())
    }


def _record_step_conn(ctx: _Context, spec: _StepSpec, c: RelationConn) -> None:
    if c.type == EXECUTES:
        rank = 0 if c.resolution != SYSTEM else (1 if "via" in c.detail else 2)
        if c.target_file_id is not None:
            tgt = ctx.files.get(c.target_file_id)
            if tgt and tgt.kind in _PROGRAM_KINDS:
                if c.target_file_id not in spec.app_prog_ids:
                    spec.app_prog_ids.append(c.target_file_id)
        if rank < spec.prog_rank:
            spec.prog_rank = rank
            spec.program = c.target_name.strip().upper()
            spec.program_file_id = (
                c.target_file_id if c.target_file_id in spec.app_prog_ids else None
            )
    elif c.type in (
        DEPENDS_ON_DATASET,
        CREATES_DATASET,
        NAMES_DATASET,
        READS_TABLE,
        WRITES_TABLE,
    ):
        spec.dd_conns.append(c)


def _classify_step_dd(
    ctx: _Context,
    c: RelationConn,
    bound_dds: set[str],
    has_app_prog: bool,
) -> tuple[str, _StoreRef | str] | None:
    """Classify one JCL step connection into ``(role, store_or_temp_key)`` where
    *role* is ``in``, ``out``, ``temp_in``, ``temp_out``, or ``None``."""
    if c.type in (READS_TABLE, WRITES_TABLE) and c.resolution != SYSTEM:
        if c.type == READS_TABLE:
            return "in", _StoreRef(ctx.canonical_table(c.target_name), STORE_DB2)
        if _sql_is_write_output(c.detail):
            return "out", _StoreRef(ctx.canonical_table(c.target_name), STORE_DB2)
        return None
    if c.target_kind != "dataset":
        return None
    if c.type == NAMES_DATASET:
        return _classify_named_dataset(ctx, c)
    return _classify_jcl_dd(ctx, c, bound_dds, has_app_prog)


def _classify_jcl_dd(
    ctx: _Context,
    c: RelationConn,
    bound_dds: set[str],
    has_app_prog: bool,
) -> tuple[str, _StoreRef | str] | None:
    dd = str(c.detail.get("ddname") or "").upper()
    if (
        _is_skip_dd(dd)
        or (has_app_prog and dd in bound_dds)
        or _is_delete_only_dd(c.detail)
    ):
        return None
    is_write = _dd_is_write(c)
    if _is_temp_dsn(c.target_name, c.detail) or c.detail.get("scratch"):
        if _is_new_delete_only(c.detail) and not c.detail.get("scratch"):
            return None
        key = c.target_name.strip().upper()
        return (
            (("temp_out" if is_write else "temp_in"), key)
            if key and key != "NULLFILE"
            else None
        )
    if _is_new_delete_only(c.detail):
        return None
    dsn = _clean_dataset(c.target_name)
    if not dsn:
        return None
    written_by = str(c.detail.get("written_by") or "")
    ref = _StoreRef(dsn, ctx.dataset_kind(dsn), dd=dd, written_by=written_by)
    return ("out" if is_write else "in"), ref


def _classify_named_dataset(
    ctx: _Context, c: RelationConn
) -> tuple[str, _StoreRef] | None:
    use = str(c.detail.get("use") or "").lower()
    if use not in ("read", "write"):
        return None
    dsn = _clean_dataset(c.target_name)
    if not dsn:
        return None
    cmd = str(c.detail.get("command") or "")
    ref = _StoreRef(
        dsn, ctx.dataset_kind(dsn), written_by=cmd if use == "write" else ""
    )
    return ("in" if use == "read" else "out"), ref


def _dd_is_write(c: RelationConn) -> bool:
    if c.detail.get("written_by"):
        return True
    if c.type == CREATES_DATASET:
        return True
    disp = jcl_api.parse_disposition(c.detail.get("disp"))
    return disp.status == "MOD"


def _aix_relations(
    ctx: _Context,
    job_file_id: int,
    job_name: str,
    step: _StepSpec,
) -> list[DataRelation]:
    out: list[DataRelation] = []
    for c in step.dd_conns:
        if c.type != NAMES_DATASET:
            continue
        cmd = str(c.detail.get("command") or "").upper()
        if "DEFINE AIX" not in cmd and "DEFINE ALTERNATEINDEX" not in cmd:
            continue
        aix = _clean_dataset(c.target_name)
        base = _clean_dataset(str(c.detail.get("relate") or ""))
        if not aix or not base or aix == base:
            continue
        out.append(
            DataRelation(
                source_name=base,
                source_kind=ctx.dataset_kind(base),
                target_name=aix,
                target_kind=ctx.dataset_kind(aix),
                program=step.program or "IDCAMS",
                program_file_id=None,
                job=job_name,
                job_file_id=job_file_id,
                step=step.name,
                via=VIA_IDCAMS_AIX,
                confidence=0.9,
                detail={"command": cmd},
            )
        )
    return out


def _is_cobol_sort_pair(
    ctx: _Context, prog_ids: Iterable[int], src: _StoreRef, dst: _StoreRef
) -> bool:
    if not src.fd or not dst.fd:
        return False
    for pid in prog_ids:
        for using, giving in ctx.cobol_sorts.get(pid, ()):
            if src.fd in using and dst.fd in giving:
                return True
    return False


def _edge_detail(
    src: _StoreRef,
    dst: _StoreRef,
    *,
    field_evidence: bool = False,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    detail: dict[str, Any] = dict(extra) if extra else {}
    pairs = (
        ("source_dd", src.dd),
        ("target_dd", dst.dd),
        ("source_fd", src.fd),
        ("target_fd", dst.fd),
        ("source_cics_file", src.cics_file),
        ("target_cics_file", dst.cics_file),
        ("source_dbd", src.dbd),
        ("target_dbd", dst.dbd),
        ("via_temp", src.via_temp),
        ("origin_step", src.origin_step if src.via_temp else ""),
        ("origin_program", src.origin_program if src.via_temp else ""),
        ("written_by", dst.written_by),
    )
    for key, value in pairs:
        if value:
            detail[key] = value
    if field_evidence:
        detail["field_evidence"] = True
    return detail


def _dedupe_refs(refs: list[_StoreRef]) -> list[_StoreRef]:
    seen: set[tuple[str, str, str, str, str]] = set()
    out: list[_StoreRef] = []
    for ref in refs:
        key = (ref.name, ref.kind, ref.dd, ref.fd, ref.via_temp)
        if key not in seen:
            seen.add(key)
            out.append(ref)
    return out


def _gather_step_io(
    ctx: _Context,
    jcl_path: str,
    job_name: str,
    step: _StepSpec,
) -> tuple[list[_StoreRef], list[_StoreRef], list[str], list[str], set[int]]:
    cob_in, cob_out, bound_dds = ctx.step_cobol_io.get(
        (jcl_path, job_name, step.name), ([], [], set())
    )
    if not cob_in and not cob_out:
        cob_in, cob_out, bound_dds = ctx.step_cobol_io.get(
            (jcl_path, "", step.name), ([], [], set())
        )
    ins: list[_StoreRef] = list(cob_in)
    outs: list[_StoreRef] = list(cob_out)
    temp_ins: list[str] = []
    temp_outs: list[str] = []
    has_app = bool(step.app_prog_ids)
    for c in step.dd_conns:
        classified = _classify_step_dd(ctx, c, bound_dds, has_app)
        if classified is None:
            continue
        role, val = classified
        if role == "in" and isinstance(val, _StoreRef):
            ins.append(val)
        elif role == "out" and isinstance(val, _StoreRef):
            outs.append(val)
        elif role == "temp_in" and isinstance(val, str):
            temp_ins.append(val)
        elif role == "temp_out" and isinstance(val, str):
            temp_outs.append(val)
    reachable = ctx.callees_of(step.app_prog_ids) if has_app else set()
    for pid in sorted(reachable):
        p_in, p_out = ctx.prog_io.get(pid, ([], []))
        ins.extend(p_in)
        outs.extend(p_out)
    return _dedupe_refs(ins), _dedupe_refs(outs), temp_ins, temp_outs, reachable


def _emit_step_relations(
    ctx: _Context,
    job_file_id: int,
    job_name: str,
    step: _StepSpec,
    ins: list[_StoreRef],
    outs: list[_StoreRef],
    reachable: set[int],
    emitted_batch: set[tuple[str, str, str, str, int]],
) -> list[DataRelation]:
    if not ins or not outs:
        return []
    relations: list[DataRelation] = []
    has_app = bool(step.app_prog_ids)
    for src in ins:
        for dst in outs:
            if (src.name, src.kind) == (dst.name, dst.kind):
                continue
            if len(relations) >= MAX_STEP_EDGES:
                return relations
            is_sort = has_app and _is_cobol_sort_pair(ctx, reachable, src, dst)
            field_ev = has_app and ctx.has_field_evidence(reachable, src, dst)
            via = (
                VIA_COBOL_SORT
                if is_sort
                else (VIA_BATCH_PROGRAM if has_app else VIA_JCL_UTILITY)
            )
            conf = 0.9 if (is_sort or field_ev) else (0.85 if has_app else 0.8)
            detail = _edge_detail(src, dst, field_evidence=field_ev)
            relations.append(
                DataRelation(
                    source_name=src.name,
                    source_kind=src.kind,
                    target_name=dst.name,
                    target_kind=dst.kind,
                    program=step.program,
                    program_file_id=step.program_file_id,
                    job=job_name,
                    job_file_id=job_file_id,
                    step=step.name,
                    via=via,
                    confidence=conf,
                    detail=detail,
                )
            )
            for pid in reachable:
                emitted_batch.add((src.name, src.kind, dst.name, dst.kind, pid))
    return relations


def _forward_temp_origins(
    temp_origins: dict[str, list[_StoreRef]],
    temp_outs: list[str],
    expanded_ins: list[_StoreRef],
    step: _StepSpec,
) -> None:
    for tkey in temp_outs:
        forwarded = [
            _StoreRef(
                ref.name,
                ref.kind,
                dd=ref.dd,
                fd=ref.fd,
                cics_file=ref.cics_file,
                dbd=ref.dbd,
                via_temp=tkey,
                origin_step=ref.origin_step or step.name,
                origin_program=ref.origin_program or step.program,
            )
            for ref in expanded_ins[:MAX_TEMP_ORIGINS]
        ]
        temp_origins[tkey] = _dedupe_refs(forwarded)


def _derive_batch_relations(
    ctx: _Context,
) -> tuple[list[DataRelation], set[tuple[str, str, str, str, int]], set[int]]:
    relations: list[DataRelation] = []
    emitted_batch: set[tuple[str, str, str, str, int]] = set()
    batch_progs: set[int] = set()
    for (job_file_id, job_name), steps in _collect_job_steps(ctx).items():
        jcl_path = ctx.files[job_file_id].path
        temp_origins: dict[str, list[_StoreRef]] = {}
        for step in steps:
            relations.extend(_aix_relations(ctx, job_file_id, job_name, step))
            if step.program in _SKIP_UTILITIES and not step.app_prog_ids:
                continue
            ins, outs, temp_ins, temp_outs, reachable = _gather_step_io(
                ctx, jcl_path, job_name, step
            )
            batch_progs.update(reachable)
            expanded_ins = list(ins)
            for tkey in temp_ins:
                expanded_ins.extend(temp_origins.get(tkey, ()))
            expanded_ins = _dedupe_refs(expanded_ins)
            _forward_temp_origins(temp_origins, temp_outs, expanded_ins, step)
            relations.extend(
                _emit_step_relations(
                    ctx,
                    job_file_id,
                    job_name,
                    step,
                    expanded_ins,
                    outs,
                    reachable,
                    emitted_batch,
                )
            )
    return relations, emitted_batch, batch_progs


def _emit_program_relations(
    ctx: _Context,
    info: RelationFile,
    scope: set[int],
    is_online: bool,
    extra: dict[str, Any],
    emitted_batch: set[tuple[str, str, str, str, int]],
) -> list[DataRelation]:
    ins: list[_StoreRef] = []
    outs: list[_StoreRef] = []
    for pid in sorted(scope):
        p_in, p_out = ctx.prog_io.get(pid, ([], []))
        ins.extend(p_in)
        outs.extend(p_out)
    ins, outs = _dedupe_refs(ins), _dedupe_refs(outs)
    if not ins or not outs:
        return []
    out: list[DataRelation] = []
    for src in ins:
        for dst in outs:
            if (src.name, src.kind) == (dst.name, dst.kind):
                continue
            if len(out) >= MAX_STEP_EDGES:
                return out
            if (
                not is_online
                and (src.name, src.kind, dst.name, dst.kind, info.id) in emitted_batch
            ):
                continue
            field_ev = ctx.has_field_evidence(scope, src, dst)
            out.append(
                DataRelation(
                    source_name=src.name,
                    source_kind=src.kind,
                    target_name=dst.name,
                    target_kind=dst.kind,
                    program=info.name.upper(),
                    program_file_id=info.id,
                    job="",
                    job_file_id=None,
                    step="",
                    via=VIA_PROGRAM,
                    confidence=0.9 if field_ev else 0.85,
                    detail=_edge_detail(src, dst, field_evidence=field_ev, extra=extra),
                )
            )
    return out


def _derive_program_relations(
    ctx: _Context,
    emitted_batch: set[tuple[str, str, str, str, int]],
    batch_progs: set[int],
) -> list[DataRelation]:
    called_progs = {tgt for targets in ctx.calls.values() for tgt in targets}
    relations: list[DataRelation] = []
    for fid, info in sorted(ctx.files.items()):
        if info.kind not in _PROGRAM_KINDS:
            continue
        txns = ctx.transactions.get(fid, [])
        is_online = bool(txns or info.traits.get("cics") or info.traits.get("ims"))
        is_root = is_online or (fid not in called_progs and fid not in batch_progs)
        scope = ctx.callees_of([fid]) if is_root else {fid}
        extra: dict[str, Any] = {}
        if is_online:
            extra["online"] = True
        if txns:
            extra["transactions"] = list(txns)
        relations.extend(
            _emit_program_relations(ctx, info, scope, is_online, extra, emitted_batch)
        )
    return relations


def _derive_ddl_relations(ctx: _Context) -> list[DataRelation]:
    out: list[DataRelation] = []
    for c in ctx.conns:
        if (
            c.type == READS_TABLE
            and c.source_kind in ("view", "alias")
            and c.detail.get("definition") == "DDL"
        ):
            src = ctx.canonical_table(c.target_name)
            dst = ctx.canonical_table(c.source_name)
            if src and dst and src != dst:
                out.append(
                    DataRelation(
                        source_name=src,
                        source_kind=STORE_DB2,
                        target_name=dst,
                        target_kind=STORE_DB2,
                        via=VIA_DDL_VIEW,
                        confidence=0.9,
                        detail={"definition": "DDL", "target_type": c.source_kind},
                    )
                )
    return out


def _dedupe_relations(relations: list[DataRelation]) -> list[DataRelation]:
    kept: dict[tuple[str, str, str, str, str, str, str, str], DataRelation] = {}
    for rel in relations:
        key = (
            rel.source_name,
            rel.source_kind,
            rel.target_name,
            rel.target_kind,
            rel.program,
            rel.job,
            rel.step,
            rel.via,
        )
        prev = kept.get(key)
        if prev is None or rel.confidence > prev.confidence:
            kept[key] = rel
    return sorted(
        kept.values(),
        key=lambda r: (
            r.source_name,
            r.source_kind,
            r.target_name,
            r.target_kind,
            r.job,
            r.step,
            r.program,
            r.via,
        ),
    )


def derive_relations(
    files: dict[int, RelationFile],
    conns: list[RelationConn],
    field_pairs: dict[int, set[tuple[str, str]]] | None = None,
) -> list[DataRelation]:
    """Derive all dataflow relations from an in-memory scan snapshot."""
    ctx = _Context(files, conns, field_pairs or {})
    batch_rels, emitted_batch, batch_progs = _derive_batch_relations(ctx)
    prog_rels = _derive_program_relations(ctx, emitted_batch, batch_progs)
    ddl_rels = _derive_ddl_relations(ctx)
    return _dedupe_relations([*batch_rels, *prog_rels, *ddl_rels])


def write_relations(con: sqlite3.Connection) -> tuple[int, str | None]:
    """Derive and store ``data_relations`` from the ``files`` and
    ``connections`` already in *con*. Returns ``(row_count, error)``."""
    try:
        con.executescript(SCHEMA)
    except sqlite3.Error as exc:
        return 0, f"{type(exc).__name__}: {exc}"[:500]
    con.execute("SAVEPOINT data_relations")
    try:
        files, conns, field_pairs = _load_snapshot(con)
        rels = derive_relations(files, conns, field_pairs)
        con.executemany(
            "INSERT INTO data_relations (source_name, source_kind, target_name,"
            " target_kind, program, program_file_id, job, job_file_id, step,"
            " via, confidence, detail_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    r.source_name,
                    r.source_kind,
                    r.target_name,
                    r.target_kind,
                    r.program,
                    r.program_file_id,
                    r.job,
                    r.job_file_id,
                    r.step,
                    r.via,
                    round(r.confidence, 4),
                    json.dumps(r.detail, sort_keys=True),
                )
                for r in rels
            ],
        )
    except Exception as exc:  # keep files, connections, flows and metrics intact
        if con.in_transaction:
            con.execute("ROLLBACK TO SAVEPOINT data_relations")
            con.execute("RELEASE SAVEPOINT data_relations")
        return 0, f"{type(exc).__name__}: {exc}"[:500]
    con.execute("RELEASE SAVEPOINT data_relations")
    return len(rels), None


def load_relations(con: sqlite3.Connection) -> list[DataRelation]:
    """Read all stored ``data_relations`` rows from *con* (``[]`` when absent)."""
    exists = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'data_relations'"
    ).fetchone()
    if exists is None:
        return []
    return [
        DataRelation(
            source_name=row[0],
            source_kind=row[1],
            target_name=row[2],
            target_kind=row[3],
            program=row[4],
            program_file_id=row[5],
            job=row[6],
            job_file_id=row[7],
            step=row[8],
            via=row[9],
            confidence=float(row[10]),
            detail=_parse_json_dict(row[11]),
        )
        for row in con.execute(
            "SELECT source_name, source_kind, target_name, target_kind,"
            " program, program_file_id, job, job_file_id, step, via,"
            " confidence, detail_json FROM data_relations ORDER BY id"
        )
    ]


def list_stores(con: sqlite3.Connection) -> list[tuple[str, str]]:
    """Every distinct ``(name, kind)`` participating in ``data_relations``."""
    exists = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'data_relations'"
    ).fetchone()
    if exists is None:
        return []
    rows = con.execute(
        "SELECT DISTINCT source_name, source_kind FROM data_relations"
        " UNION"
        " SELECT DISTINCT target_name, target_kind FROM data_relations"
        " ORDER BY 1, 2"
    ).fetchall()
    return [(str(r[0]), str(r[1])) for r in rows]


def _resolve_store_key(
    relations: Sequence[DataRelation],
    store_name: str,
    store_kind: str | None,
) -> tuple[str, str]:
    wanted = jcl_api.dataset_key(store_name.strip().upper())
    raw = store_name.strip().upper()
    if store_kind:
        return raw if store_kind not in (
            STORE_DATASET,
            STORE_VSAM,
        ) else wanted, store_kind
    stores: set[tuple[str, str]] = set()
    for r in relations:
        stores.add((r.source_name, r.source_kind))
        stores.add((r.target_name, r.target_kind))
    for candidate in (raw, wanted):
        hits = sorted(s for s in stores if s[0] == candidate)
        if hits:
            return hits[0]
    return wanted, STORE_DATASET


def _bfs_direction(
    start: tuple[str, str],
    adj: dict[tuple[str, str], list[DataRelation]],
    *,
    upstream: bool,
    max_depth: int,
) -> tuple[list[LineageNode], list[DataRelation], list[tuple[str, str]]]:
    depths: dict[tuple[str, str], int] = {start: 0}
    queue: deque[tuple[str, str]] = deque([start])
    edges: list[DataRelation] = []
    seen_edges: set[int] = set()
    cycles: list[tuple[str, str]] = []
    while queue:
        cur = queue.popleft()
        cur_depth = depths[cur]
        if cur_depth >= max_depth:
            continue
        for rel in adj.get(cur, ()):
            nxt = (
                (rel.source_name, rel.source_kind)
                if upstream
                else (rel.target_name, rel.target_kind)
            )
            edge_id = id(rel)
            if edge_id not in seen_edges:
                seen_edges.add(edge_id)
                edges.append(rel)
            if nxt in depths:
                pair = (rel.source_name, rel.target_name)
                if nxt == start or depths[nxt] <= cur_depth:
                    if pair not in cycles:
                        cycles.append(pair)
                continue
            depths[nxt] = cur_depth + 1
            queue.append(nxt)
    nodes = [
        LineageNode(name=name, kind=kind, depth=depth)
        for (name, kind), depth in sorted(
            ((k, d) for k, d in depths.items() if d > 0),
            key=lambda item: (item[1], item[0][0], item[0][1]),
        )
    ]
    return nodes, edges, cycles


def lineage_from_relations(
    relations: Sequence[DataRelation],
    store_name: str,
    *,
    store_kind: str | None = None,
    max_depth: int = 10,
) -> StoreLineage:
    """Compute multi-hop predecessors and successors of *store_name* from
    *relations*, guarding against cycles."""
    center = _resolve_store_key(relations, store_name, store_kind)
    forward: dict[tuple[str, str], list[DataRelation]] = defaultdict(list)
    reverse: dict[tuple[str, str], list[DataRelation]] = defaultdict(list)
    for rel in relations:
        forward[(rel.source_name, rel.source_kind)].append(rel)
        reverse[(rel.target_name, rel.target_kind)].append(rel)
    depth = max(0, max_depth)
    preds, up_edges, up_cycles = _bfs_direction(
        center, reverse, upstream=True, max_depth=depth
    )
    succs, down_edges, down_cycles = _bfs_direction(
        center, forward, upstream=False, max_depth=depth
    )
    cycles = list(dict.fromkeys([*up_cycles, *down_cycles]))
    return StoreLineage(
        store=center,
        predecessors=preds,
        successors=succs,
        upstream_edges=up_edges,
        downstream_edges=down_edges,
        cycles=cycles,
    )


def query_lineage(
    con: sqlite3.Connection,
    store_name: str,
    *,
    store_kind: str | None = None,
    max_depth: int = 10,
) -> StoreLineage:
    """Query multi-hop upstream and downstream lineage of *store_name* from
    the scan database in *con*."""
    return lineage_from_relations(
        load_relations(con),
        store_name,
        store_kind=store_kind,
        max_depth=max_depth,
    )
