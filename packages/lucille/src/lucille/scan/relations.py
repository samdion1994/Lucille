"""Derived dataflow relations between datasets, VSAM files, DB2 tables and IMS
databases/segments, stored in the scan database (schema version 13).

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
import logging
import re
from collections import Counter, defaultdict, deque
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from lucille.core.db import (
    DB_ERRORS,
    DbConnection,
    exec_script,
    has_table,
    is_postgres,
    table_columns,
)
from lucille.jcl import api as jcl_api
from lucille.scan import db as scan_db
from lucille.scan import derived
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

log = logging.getLogger(__name__)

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


class _CapStats:
    """What :data:`MAX_STEP_EDGES` cut off while deriving one scan's
    relations: the steps and programs that hit the cap, the edges they
    emitted and the edges the cap dropped, by ``(source_kind, target_kind)``
    and by ``via``."""

    def __init__(self) -> None:
        self.steps = 0
        self.programs = 0
        self.emitted = 0
        self.dropped = 0
        self.dropped_by_kind: Counter[tuple[str, str]] = Counter()
        self.dropped_by_via: Counter[str] = Counter()

    def record(
        self,
        *,
        program: bool,
        emitted: int,
        dropped: Iterable[tuple[str, str]],
        via: str,
    ) -> None:
        if program:
            self.programs += 1
        else:
            self.steps += 1
        self.emitted += emitted
        count = 0
        for kind in dropped:
            count += 1
            self.dropped_by_kind[kind] += 1
        self.dropped += count
        self.dropped_by_via[via] += count

    def merge(self, other: _CapStats) -> None:
        """Union another derivation's cap counts into this one's."""
        self.steps += other.steps
        self.programs += other.programs
        self.emitted += other.emitted
        self.dropped += other.dropped
        self.dropped_by_kind.update(other.dropped_by_kind)
        self.dropped_by_via.update(other.dropped_by_via)

    def log(self) -> None:
        """One WARNING naming what the cap cut off, or nothing when it cut
        nothing off."""
        if not self.dropped:
            return
        kinds = ", ".join(
            f"{src}->{dst} {count}"
            for (src, dst), count in self.dropped_by_kind.most_common(5)
        )
        log.warning(
            "data relations capped at %d edges per step/program: %d step(s) and"
            " %d program(s) hit the cap, %d edge(s) emitted, %d dropped"
            " (%s; by via: %s)",
            MAX_STEP_EDGES,
            self.steps,
            self.programs,
            self.emitted,
            self.dropped,
            kinds,
            ", ".join(f"{via} {count}" for via, count in self.dropped_by_via.items()),
        )


SCHEMA = """
CREATE TABLE IF NOT EXISTS data_relations (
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
CREATE INDEX IF NOT EXISTS ix_data_relations_source
    ON data_relations(source_name, source_kind);
CREATE INDEX IF NOT EXISTS ix_data_relations_target
    ON data_relations(target_name, target_kind);
CREATE INDEX IF NOT EXISTS ix_data_relations_program
    ON data_relations(program_file_id);
CREATE INDEX IF NOT EXISTS ix_data_relations_job ON data_relations(job_file_id);
"""


def _statements(script: str) -> list[str]:
    return [part.strip() for part in script.split(";") if part.strip()]


#: The ``data_relations`` indexes, built only once the rows are in: an
#: index built over the rows in one go is several times faster than one
#: kept up row by row during the bulk insert.
DEFERRED_INDEXES = tuple(
    part for part in _statements(SCHEMA) if part.upper().startswith("CREATE INDEX")
)

#: :data:`SCHEMA` without :data:`DEFERRED_INDEXES`.
SCHEMA_FIRST = ";\n".join(
    part for part in _statements(SCHEMA) if part not in DEFERRED_INDEXES
)


def _drop_deferred_indexes(con: DbConnection) -> None:
    for statement in DEFERRED_INDEXES:
        name = statement.split(" ON ")[0].rsplit(None, 1)[-1]
        con.execute(f"DROP INDEX IF EXISTS {name}")


def create_deferred_indexes(con: DbConnection) -> None:
    """Build :data:`DEFERRED_INDEXES` (a database written with
    :data:`SCHEMA_FIRST`, once its rows are in)."""
    for statement in DEFERRED_INDEXES:
        con.execute(statement)


#: SQLite cache for the bulk relation insert and deferred-index build: the
#: default 2 MiB spills the table b-tree constantly. Pages are only
#: allocated on demand, so the cap costs nothing on small databases.
_BULK_CACHE_SIZE = -262144  # 256 MiB, in KiB


@contextmanager
def _bulk_cache(con: DbConnection) -> Iterator[None]:
    """A larger SQLite page cache for the bulk insert and index build,
    restored after. PostgreSQL takes no such pragma."""
    if is_postgres(con):
        yield
        return
    previous = con.execute("PRAGMA cache_size").fetchone()[0]
    con.execute(f"PRAGMA cache_size = {_BULK_CACHE_SIZE}")
    try:
        yield
    finally:
        con.execute(f"PRAGMA cache_size = {previous}")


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
    #: The DDs that feed this output, when its utility pairs them (an
    #: ICETOOL operator's ``FROM``); empty: every input of the step.
    written_from: tuple[str, ...] = ()
    #: The DD of the current step an input arrived through (a temporary
    #: dataset's DD for the origins it carries).
    step_dd: str = ""
    #: What else names this input in its step's ``written_from`` lists: the
    #: ``#REPROn`` / ``#ALTERn`` keys of IDCAMS commands naming it by dataset.
    pair_keys: tuple[str, ...] = ()
    #: True for rename sources (e.g. ``IDCAMS ALTER OLD NEWNAME(NEW)``) that
    #: only feed outputs explicitly naming one of their ``pair_keys``.
    paired_only: bool = False

    @property
    def in_dd(self) -> str:
        return self.step_dd or self.dd

    def fed_into(self, written_from: tuple[str, ...]) -> bool:
        """Whether this input feeds an output whose utility pairs it with
        *written_from* (empty: every non-paired-only input of the step does)."""
        if not written_from:
            return not self.paired_only
        if self.in_dd and self.in_dd in written_from:
            return True
        return not self.step_dd and any(k in written_from for k in self.pair_keys)


#: The IF/THEN/ELSE branches a step runs in (``("IF1.THEN",)``); ``()``
#: outside any IF.
_Branch = tuple[str, ...]


def _parse_json_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


_MEMBER_REF = re.compile(r"[^()]+\([A-Z@#$][A-Z0-9@#$]{0,7}\)")


def _clean_dataset(name: str, *, members: bool = False) -> str | None:
    """Base dataset name (GDG generation stripped); None for blank, temporary,
    NULLFILE or PDS member ``LIB(MEM)``, which *members* keeps as it is (a
    member a step copies as data)."""
    raw = name.strip().upper()
    if not raw or raw == "NULLFILE" or raw.startswith("&"):
        return None
    base = jcl_api.dataset_key(raw)
    if not base or base.startswith("&"):
        return None
    if base.endswith(")"):
        return base if members and _MEMBER_REF.fullmatch(base) else None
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
    con: DbConnection,
) -> tuple[
    dict[int, RelationFile],
    list[RelationConn],
    dict[int, set[tuple[str, str]]] | _FieldPairs,
]:
    cols = set(table_columns(con, "files"))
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


class _FieldPairs:
    """Collect possible evidence, then retain only matching field flows."""

    def __init__(self, con: DbConnection) -> None:
        self._con = con
        self._programs: set[int] = set()
        self._candidates: set[tuple[str, str]] = set()

    def collect(
        self, prog_ids: Iterable[int], src_keys: set[str], dst_keys: set[str]
    ) -> None:
        self._programs.update(prog_ids)
        self._candidates.update((src, dst) for src in src_keys for dst in dst_keys)

    def collect_pairs(
        self, prog_ids: Iterable[int], pairs: Iterable[tuple[str, str]]
    ) -> None:
        self._programs.update(prog_ids)
        self._candidates.update(pairs)

    def fresh(self) -> _FieldPairs:
        """A fresh collector over the same connection, for one job's
        candidates: the scan's collector unions them after derivation."""
        return _FieldPairs(self._con)

    def resolve(self) -> dict[int, set[tuple[str, str]]]:
        found: dict[int, set[tuple[str, str]]] = defaultdict(set)
        if not self._candidates or not self._programs:
            return found
        # only the programs in scope: the table holds every program's flows
        # (184,676 rows on the examples corpus, 3,559 of them in scope)
        marks = ", ".join("?" * len(self._programs))
        for file_id, src, dst in self._con.execute(
            "SELECT file_id, source, target FROM field_flows"
            f" WHERE file_id IN ({marks})"  # noqa: S608
            " AND source != '' AND target != '' AND source != target",
            tuple(self._programs),
        ):
            pair = (str(src).upper(), str(dst).upper())
            if pair in self._candidates:
                found[int(file_id)].add(pair)
        return found


class _FieldEvidence:
    """Per-step field-evidence check: the program set and field pairs are
    resolved once, not for every input/output pair."""

    def __init__(self, ctx: _Context, prog_ids: Iterable[int]) -> None:
        self._lazy: _FieldPairs | None = None
        self._prog_ids: tuple[int, ...] = ()
        self._pairs: set[tuple[str, str]] = set()
        self._candidates: set[tuple[str, str]] = set()
        if isinstance(ctx.field_pairs, _FieldPairs):
            self._lazy = ctx.field_pairs
            self._prog_ids = tuple(prog_ids)
        else:
            for pid in prog_ids:
                found = ctx.field_pairs.get(pid)
                if found:
                    self._pairs.update(found)

    def check(self, src: _StoreRef, dst: _StoreRef) -> bool:
        if self._lazy is not None:
            for sk in (src.fd, src.name):
                if not sk:
                    continue
                for dk in (dst.fd, dst.name):
                    if dk:
                        self._candidates.add((sk, dk))
            return False
        for sk in (src.fd, src.name):
            if not sk:
                continue
            for dk in (dst.fd, dst.name):
                if dk and (sk, dk) in self._pairs:
                    return True
        return False

    def finish(self) -> None:
        if self._lazy is not None and self._candidates:
            self._lazy.collect_pairs(self._prog_ids, self._candidates)


def _load_field_flow_pairs(
    con: DbConnection,
) -> dict[int, set[tuple[str, str]]] | _FieldPairs:
    """Optional field-flow store/FD pairs, read after candidates are known."""
    return _FieldPairs(con) if has_table(con, "field_flows") else {}


class _Context:
    """Indices over one scan snapshot used to derive dataflow relations."""

    def __init__(
        self,
        files: dict[int, RelationFile],
        conns: list[RelationConn],
        field_pairs: dict[int, set[tuple[str, str]]] | _FieldPairs,
    ) -> None:
        self.files = files
        self.conns = conns
        self._names: dict[str, int] | None = None
        self.field_pairs = field_pairs
        self.cics_to_dsn = _build_cics_map(conns)
        self.vsam_dsns = _build_vsam_set(conns, self.cics_to_dsn)
        self.table_canon = _build_table_canonical(files)
        self.segment_dbd, self.shared_segments = _build_segment_dbd(files, conns)
        self.prog_segment_dbds = _build_program_segment_dbds(files, conns)
        self.prog_dd_dirs = _build_program_dd_directions(files, conns)
        self.calls = _build_call_graph(files, conns)
        self.transactions = _build_transactions(conns)
        self.run_procs = _build_run_procs(files, conns)
        self.cobol_sorts = _build_cobol_sorts(conns)
        self.prog_io = _build_program_non_jcl_io(self)
        self.step_cobol_io = _build_step_cobol_io(self)
        #: What :data:`MAX_STEP_EDGES` cut off while deriving this snapshot.
        self.caps = _CapStats()

    def owner_of(self, file_id: int) -> str:
        """The program file's name, or its path when another program file
        has the same name (store names must not join two programs). A path
        owner always holds a ``/`` (``./PAYROLL`` for a root file), which no
        program name does, so it never spells another program's name."""
        if self._names is None:
            self._names = defaultdict(int)
            for each in self.files.values():
                if each.kind in _PROGRAM_KINDS:
                    self._names[each.name.strip().upper()] += 1
        info = self.files.get(file_id)
        if info is None:
            return str(file_id)
        name = info.name.strip().upper()
        if name and self._names.get(name, 0) == 1:
            return name
        return info.path if "/" in info.path else f"./{info.path}"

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
        if isinstance(self.field_pairs, _FieldPairs):
            self.field_pairs.collect(prog_ids, src_keys, dst_keys)
            return False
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
) -> tuple[dict[str, str], set[str]]:
    """``(segment -> its only DBD, segments more than one DBD defines)``.

    A segment name two DBDs define gets no default DBD: a call that names
    no DBD stays unresolved rather than joining the first DBD's segment."""
    dbds_of: dict[str, set[str]] = defaultdict(set)
    for info in files.values():
        dbds = info.defines.get("dbd", ())
        if len(dbds) == 1:
            dbd = dbds[0].upper()
            for seg in info.defines.get("ims_segment", ()):
                dbds_of[seg.upper()].add(dbd)
    for c in conns:
        if c.type == USES_IMS_SEGMENT and c.detail.get("dbd"):
            dbds_of[c.target_name.strip().upper()].add(str(c.detail["dbd"]).upper())
    unique = {seg: next(iter(d)) for seg, d in dbds_of.items() if len(d) == 1}
    shared = {seg for seg, d in dbds_of.items() if len(d) > 1}
    return unique, shared


def _build_program_dd_directions(
    files: dict[int, RelationFile], conns: list[RelationConn]
) -> dict[int, dict[str, set[str]]]:
    """program file -> DD name -> ``{"read", "write", "extend", "replace"}``:
    how the program opens each file it reads or writes through a DD (a
    temporary DD has no dataset row to bind it, so its direction comes from
    here). ``extend`` and ``replace`` are kept apart, so a step whose caller
    opens a DD OUTPUT and whose callee opens it EXTEND still replaces it."""
    out: dict[int, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for c in conns:
        if c.type not in (READS_FILE, WRITES_FILE) or c.target_kind != "file":
            continue
        info = files.get(c.source_file_id)
        dd = str(c.detail.get("ddname") or "").strip().upper()
        if info is None or info.kind not in _PROGRAM_KINDS or not dd:
            continue
        if c.detail.get("assign_using"):
            # ASSIGN USING: which DD the program opens is known at run time
            # only; the key is no DD name, so the step is not sure of its DDs
            out[c.source_file_id].setdefault(_RUNTIME_DD, set())
        found = out[c.source_file_id][dd]
        found.add("read" if c.type == READS_FILE else "write")
        if c.type == WRITES_FILE:
            ops = {str(op).upper() for op in c.detail.get("operations") or ()}
            # "replace": an OPEN OUTPUT (or a write whose mode is unknown)
            found.add("extend" if ops and ops <= {"EXTEND"} else "replace")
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


def _build_program_segment_dbds(
    files: dict[int, RelationFile], conns: list[RelationConn]
) -> dict[int, dict[str, set[str]]]:
    """program file -> segment -> the DBDs its PSBs make it sensitive to.
    A program's PSBs are those a JCL step names for it (``DLIBATCH``
    ``PSB=``) and the PSB named like the program (the usual IMS pairing)."""
    psb_segs: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for c in conns:
        if c.type == USES_IMS_SEGMENT and c.source_kind == "psb":
            dbd = str(c.detail.get("dbd") or "").strip().upper()
            if dbd:
                seg = c.target_name.strip().upper()
                psb_segs[c.source_name.strip().upper()][seg].add(dbd)
    if not psb_segs:
        return {}
    psbs_of: dict[int, set[str]] = defaultdict(set)
    for c in conns:
        if c.type == EXECUTES and c.target_file_id is not None and c.detail.get("psb"):
            psbs_of[c.target_file_id].add(str(c.detail["psb"]).strip().upper())
    for fid, info in files.items():
        if info.kind in _PROGRAM_KINDS and info.name.strip().upper() in psb_segs:
            psbs_of[fid].add(info.name.strip().upper())
    out: dict[int, dict[str, set[str]]] = {}
    for fid, psbs in psbs_of.items():
        segs: dict[str, set[str]] = defaultdict(set)
        for psb in psbs:
            for seg, dbds in psb_segs.get(psb, {}).items():
                segs[seg] |= dbds
        out[fid] = segs
    return out


def _segment_store(ctx: _Context, c: RelationConn) -> _StoreRef:
    """The IMS segment *c* uses. A segment name more than one DBD defines is
    stored as ``DBD.SEGMENT`` when the call names its DBD or the program's
    PSB leaves one, and as ``SEGMENT@PROGRAM`` when neither does (the
    program's path in place of its name when two files share the name): an
    unresolved use is the program's own vertex, never joined with another
    program's on the segment name alone."""
    seg = c.target_name.strip().upper()
    explicit = str(c.detail.get("dbd") or "").strip().upper()
    if seg in ctx.shared_segments:
        if not explicit:
            dbds = ctx.prog_segment_dbds.get(c.source_file_id, {}).get(seg, set())
            explicit = next(iter(dbds)) if len(dbds) == 1 else ""
        if explicit:
            return _StoreRef(f"{explicit}.{seg}", STORE_IMS_SEGMENT, dbd=explicit)
        return _StoreRef(f"{seg}@{ctx.owner_of(c.source_file_id)}", STORE_IMS_SEGMENT)
    return _StoreRef(
        seg, STORE_IMS_SEGMENT, dbd=explicit or ctx.segment_dbd.get(seg, "")
    )


def _effective_sql_type(c: RelationConn) -> str:
    if c.type == USES_VIEW:
        return str(c.detail.get("table_type") or READS_TABLE)
    return c.type


def _sql_conn_io(
    ctx: _Context, c: RelationConn
) -> tuple[list[_StoreRef], list[_StoreRef]]:
    eff = _effective_sql_type(c)
    if eff == READS_TABLE:
        return [_StoreRef(ctx.canonical_table(c.target_name), STORE_DB2)], []
    if eff == WRITES_TABLE and _sql_is_write_output(c.detail):
        return [], [_StoreRef(ctx.canonical_table(c.target_name), STORE_DB2)]
    return [], []


def _program_conn_io(
    ctx: _Context, c: RelationConn
) -> tuple[list[_StoreRef], list[_StoreRef]]:
    """Inputs and outputs contributed by one non-JCL connection of a program."""
    if c.resolution == SYSTEM:
        return [], []
    if c.type in (READS_TABLE, WRITES_TABLE, USES_VIEW) and c.target_kind in (
        "table",
        "view",
    ):
        return _sql_conn_io(ctx, c)
    if c.type == USES_IMS_SEGMENT and c.target_kind == "ims_segment":
        ref = _segment_store(ctx, c)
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
    branch: _Branch = ()
    #: Runs only when the job fails (``COND=ONLY``, ``IF ABEND``).
    failure_only: bool = False
    #: Runs an IMS program (DFSRRC00 ``PARM='DLI,...'``): its databases are
    #: reached through DL/I, by segment, not through their DDs.
    ims: bool = False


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
    if c.detail.get("failure_only") and c.type == EXECUTES:
        spec.failure_only = True
    if c.type == EXECUTES and c.detail.get("region"):
        spec.ims = True
    branch = str(c.detail.get("branch") or "")
    if branch and not spec.branch:
        spec.branch = tuple(branch.split("/"))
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
        USES_VIEW,
    ):
        spec.dd_conns.append(c)


@dataclass(frozen=True)
class _TempDD:
    """A step's DD for an intra-job temporary dataset."""

    key: str
    dd: str
    written_from: tuple[str, ...] = ()
    #: Written at its end (``OPEN EXTEND``, ``DISP=MOD``): what it held stays.
    append: bool = False


_Classified = tuple[str, "_StoreRef | _TempDD"]


def _classify_step_dd(
    ctx: _Context,
    c: RelationConn,
    bound_dds: set[str],
    prog_dirs: dict[str, set[str]] | None,
) -> list[_Classified]:
    """Classify one JCL step connection into ``(role, store_or_temp)`` pairs
    where *role* is ``in``, ``out``, ``temp_in`` or ``temp_out``. *prog_dirs*
    (DD -> directions) is how the step's programs open their files, None
    for a utility step."""
    if c.type in (READS_TABLE, WRITES_TABLE, USES_VIEW) and c.resolution != SYSTEM:
        eff = _effective_sql_type(c)
        table = ctx.canonical_table(c.target_name)
        if eff == READS_TABLE:
            key = str(c.detail.get("pair_key") or "")
            keys = (key.upper(),) if key else ()
            return [("in", _StoreRef(table, STORE_DB2, pair_keys=keys))]
        if eff == WRITES_TABLE and _sql_is_write_output(c.detail):
            fed = tuple(str(x).upper() for x in c.detail.get("written_from") or ())
            return [("out", _StoreRef(table, STORE_DB2, written_from=fed))]
        return []
    if c.target_kind != "dataset":
        return []
    if c.type == NAMES_DATASET:
        named = _classify_named_dataset(ctx, c)
        return [named] if named else []
    return _classify_jcl_dd(ctx, c, bound_dds, prog_dirs)


def _classify_jcl_dd(
    ctx: _Context,
    c: RelationConn,
    bound_dds: set[str],
    prog_dirs: dict[str, set[str]] | None,
) -> list[_Classified]:
    dd = str(c.detail.get("ddname") or "").upper()
    if (
        _is_skip_dd(dd)
        or (prog_dirs is not None and dd in bound_dds)
        or _is_delete_only_dd(c.detail)
    ):
        return []
    written_from = tuple(str(x).upper() for x in c.detail.get("written_from") or ())
    if _is_temp_dsn(c.target_name, c.detail) or c.detail.get("scratch"):
        return _classify_temp_dd(c, dd, prog_dirs, written_from)
    if _is_new_delete_only(c.detail):
        return []
    dsn = _clean_dataset(c.target_name, members=True)
    if not dsn:
        return []
    written_by = str(c.detail.get("written_by") or "")
    ref = _StoreRef(
        dsn,
        ctx.dataset_kind(dsn),
        dd=dd,
        written_by=written_by,
        written_from=written_from,
    )
    return [("out" if _dd_is_write(c) else "in", ref)]


def _classify_temp_dd(
    c: RelationConn,
    dd: str,
    prog_dirs: dict[str, set[str]] | None,
    written_from: tuple[str, ...],
) -> list[_Classified]:
    """A temporary DD's roles: how the step's programs open it when they
    do (an existing ``&&WORK`` opened OUTPUT is written whatever its DISP),
    its disposition otherwise."""
    if _is_new_delete_only(c.detail) and not c.detail.get("scratch"):
        return []
    key = c.target_name.strip().upper()
    if not key or key == "NULLFILE":
        return []
    dirs = (prog_dirs or {}).get(dd) if dd else None
    if dirs:
        append = "extend" in dirs and "replace" not in dirs
        temp = _TempDD(key, dd, written_from, append=append)
        roles = (["temp_in"] if "read" in dirs else []) + (
            ["temp_out"] if "write" in dirs else []
        )
        return [(role, temp) for role in roles]
    mod = jcl_api.parse_disposition(c.detail.get("disp")).status == "MOD"
    temp = _TempDD(key, dd, written_from, append=mod)
    return [("temp_out" if _dd_is_write(c) else "temp_in", temp)]


def _classify_named_dataset(
    ctx: _Context, c: RelationConn
) -> tuple[str, _StoreRef] | None:
    use = str(c.detail.get("use") or "").lower()
    pair_keys = tuple(str(x).upper() for x in c.detail.get("repro_keys") or ())
    is_rename_source = use == "delete" and bool(pair_keys)
    if use not in ("read", "write") and not is_rename_source:
        return None
    dsn = _clean_dataset(c.target_name)
    if not dsn:
        return None
    cmd = str(c.detail.get("command") or "")
    is_in = use == "read" or is_rename_source
    ref = _StoreRef(
        dsn,
        ctx.dataset_kind(dsn),
        written_by=cmd if use == "write" else "",
        written_from=tuple(str(x).upper() for x in c.detail.get("written_from") or ())
        if use == "write"
        else (),
        pair_keys=pair_keys if is_in else (),
        paired_only=is_rename_source,
    )
    return ("in" if is_in else "out"), ref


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


def _sort_pairs_for(
    ctx: _Context, prog_ids: Iterable[int]
) -> list[tuple[set[str], set[str]]]:
    """The COBOL ``SORT`` using/giving pairs of *prog_ids*, gathered once
    per step instead of once per input/output pair."""
    pairs: list[tuple[set[str], set[str]]] = []
    for pid in prog_ids:
        pairs.extend(ctx.cobol_sorts.get(pid, ()))
    return pairs


def _is_sort_pair(
    pairs: list[tuple[set[str], set[str]]], src: _StoreRef, dst: _StoreRef
) -> bool:
    if not src.fd or not dst.fd:
        return False
    for using, giving in pairs:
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
    # written_from is part of a ref: two LOADs into one table from
    # different inputs are two writes, each fed by its own input
    # pair_keys are merged: ``T`` and ``APP.T`` read by one DSNTIAUL are one
    # table, and each name's SYSREC output keeps its feed
    seen: dict[tuple[str, str, str, str, str, str, tuple[str, ...]], int] = {}
    out: list[_StoreRef] = []
    for ref in refs:
        key = (
            ref.name,
            ref.kind,
            ref.dd,
            ref.fd,
            ref.via_temp,
            ref.step_dd,
            ref.written_from,
        )
        at = seen.get(key)
        if at is None:
            seen[key] = len(out)
            out.append(ref)
        elif not set(ref.pair_keys) <= set(out[at].pair_keys) or (
            out[at].paired_only and not ref.paired_only
        ):
            merged = tuple(sorted({*out[at].pair_keys, *ref.pair_keys}))
            out[at] = replace(
                out[at],
                pair_keys=merged,
                paired_only=out[at].paired_only and ref.paired_only,
            )
    return out


@dataclass
class _StepIO:
    ins: list[_StoreRef] = field(default_factory=list)
    outs: list[_StoreRef] = field(default_factory=list)
    temp_ins: list[_TempDD] = field(default_factory=list)
    temp_outs: list[_TempDD] = field(default_factory=list)
    reachable: set[int] = field(default_factory=set)

    def add(self, role: str, val: _StoreRef | _TempDD) -> None:
        if isinstance(val, _StoreRef):
            (self.ins if role == "in" else self.outs).append(val)
        elif role == "temp_in":
            self.temp_ins.append(val)
        else:
            self.temp_outs.append(val)


def _step_prog_dirs(ctx: _Context, reachable: set[int]) -> dict[str, set[str]]:
    dirs: dict[str, set[str]] = defaultdict(set)
    for pid in reachable:
        for dd, found in ctx.prog_dd_dirs.get(pid, {}).items():
            dirs[dd] |= found
    return dirs


def _gather_step_io(
    ctx: _Context,
    jcl_path: str,
    job_name: str,
    step: _StepSpec,
) -> _StepIO:
    cob_in, cob_out, bound_dds = ctx.step_cobol_io.get(
        (jcl_path, job_name, step.name), ([], [], set())
    )
    if not cob_in and not cob_out:
        cob_in, cob_out, bound_dds = ctx.step_cobol_io.get(
            (jcl_path, "", step.name), ([], [], set())
        )
    has_app = bool(step.app_prog_ids)
    io = _StepIO(list(cob_in), list(cob_out))
    io.reachable = ctx.callees_of(step.app_prog_ids) if has_app else set()
    prog_dirs = _step_prog_dirs(ctx, io.reachable) if has_app else None
    # a program that opens a file by a name it holds at run time (ASSIGN
    # USING WS-DD: the scan saw the data item, not a DD) may open any DD
    sure = prog_dirs is not None and all(_DD_NAME.fullmatch(dd) for dd in prog_dirs)
    for c in step.dd_conns:
        if step.ims and sure and _ims_database_dd(c, prog_dirs or {}):
            continue
        for role, val in _classify_step_dd(ctx, c, bound_dds, prog_dirs):
            io.add(role, val)
    for pid in sorted(io.reachable):
        p_in, p_out = ctx.prog_io.get(pid, ([], []))
        io.ins.extend(p_in)
        io.outs.extend(p_out)
    io.ins, io.outs = _dedupe_refs(io.ins), _dedupe_refs(io.outs)
    return io


#: What a DD name can be; a file's ``ddname`` that is not one is the data
#: item an ``ASSIGN USING`` names.
_DD_NAME = re.compile(r"[A-Z@#$][A-Z0-9@#$]{0,7}")
#: The program-DD key of a program with an ``ASSIGN USING`` file (scan
#: detail ``assign_using``), whose data item may look like a DD name.
_RUNTIME_DD = "*ASSIGN USING*"


def _ims_database_dd(c: RelationConn, prog_dirs: dict[str, set[str]]) -> bool:
    """A DD of an IMS step that its programs open no file on: a database
    (or its index) the region reaches by DL/I, or an IMS DD of its own. The
    segment the program calls stands for the database; the DD would show
    it a second time, as a plain read."""
    if c.target_kind != "dataset" or c.type == NAMES_DATASET:
        return False
    dd = str(c.detail.get("ddname") or "").upper()
    return bool(dd) and dd not in prog_dirs and not c.detail.get("written_by")


def _feeds(src: _StoreRef, dst: _StoreRef) -> bool:
    """Whether *src* can feed *dst* in one step: not the same store, and
    one of *dst*'s paired input DDs when its utility pairs them."""
    if (src.name, src.kind) == (dst.name, dst.kind):
        return False
    return src.fed_into(dst.written_from)


def _step_outputs_by_dd(
    outs: list[_StoreRef],
) -> tuple[dict[str, list[tuple[int, _StoreRef]]], list[tuple[int, _StoreRef]]]:
    """The step's outputs split into those a utility pairs with an input DD
    (``written_from``, by DD) and the rest, each with its position in
    *outs* so a lookup keeps the original order."""
    paired: dict[str, list[tuple[int, _StoreRef]]] = {}
    unpaired: list[tuple[int, _StoreRef]] = []
    for index, dst in enumerate(outs):
        if dst.written_from:
            for dd in dst.written_from:
                paired.setdefault(dd, []).append((index, dst))
        else:
            unpaired.append((index, dst))
    return paired, unpaired


def _fed_outputs(
    src: _StoreRef,
    outs: list[_StoreRef],
    paired: dict[str, list[tuple[int, _StoreRef]]],
    unpaired: list[tuple[int, _StoreRef]],
) -> list[_StoreRef]:
    """The outputs *src* can feed in its step, in *outs* order: every
    unpaired one (unless *src* is paired-only), plus the paired ones whose
    ``written_from`` names one of *src*'s DDs."""
    if not paired:
        return outs
    chosen: dict[int, _StoreRef] = {}
    if not src.paired_only:
        for index, dst in unpaired:
            chosen[index] = dst
    keys = (src.in_dd, *(src.pair_keys if not src.step_dd else ()))
    for dd in keys:
        for index, dst in paired.get(dd, ()):
            chosen[index] = dst
    return [chosen[i] for i in sorted(chosen)]


def _dropped_edges(
    ins: list[_StoreRef],
    outs: list[_StoreRef],
    paired: dict[str, list[tuple[int, _StoreRef]]],
    unpaired: list[tuple[int, _StoreRef]],
    src: _StoreRef,
    dst: _StoreRef,
) -> list[tuple[str, str]]:
    """The ``(source_kind, target_kind)`` of every edge the cap drops from
    *src*/*dst* on: the rest of *src*'s outputs and every later input's."""
    dropped: list[tuple[str, str]] = []
    started = False
    for each in ins:
        for out in _fed_outputs(each, outs, paired, unpaired):
            if not started:
                if each is src and out is dst:
                    started = True
                continue
            if (each.name, each.kind) != (out.name, out.kind):
                dropped.append((each.kind, out.kind))
    return dropped


def _emit_step_relations(
    ctx: _Context,
    job_file_id: int,
    job_name: str,
    step: _StepSpec,
    ins: list[_StoreRef],
    io: _StepIO,
    emitted_batch: dict[tuple[str, str, str, str], set[int]],
) -> list[DataRelation]:
    outs, reachable = io.outs, io.reachable
    if not ins or not outs:
        return []
    relations: list[DataRelation] = []
    has_app = bool(step.app_prog_ids)
    sort_pairs = _sort_pairs_for(ctx, reachable) if has_app else []
    evidence = _FieldEvidence(ctx, reachable) if has_app else None
    paired, unpaired = _step_outputs_by_dd(outs)
    for src in ins:
        for dst in _fed_outputs(src, outs, paired, unpaired):
            if (src.name, src.kind) == (dst.name, dst.kind):
                continue
            if len(relations) >= MAX_STEP_EDGES:
                if evidence is not None:
                    evidence.finish()
                ctx.caps.record(
                    program=False,
                    emitted=len(relations),
                    dropped=_dropped_edges(ins, outs, paired, unpaired, src, dst),
                    via=VIA_BATCH_PROGRAM if has_app else VIA_JCL_UTILITY,
                )
                return relations
            is_sort = has_app and _is_sort_pair(sort_pairs, src, dst)
            field_ev = evidence.check(src, dst) if evidence is not None else False
            via = (
                VIA_COBOL_SORT
                if is_sort
                else (VIA_BATCH_PROGRAM if has_app else VIA_JCL_UTILITY)
            )
            conf = 0.9 if (is_sort or field_ev) else (0.85 if has_app else 0.8)
            detail = _edge_detail(src, dst, field_evidence=field_ev)
            if step.failure_only:
                detail["on_failure"] = True
            rel = DataRelation(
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
            relations.append(rel)
            emitted_batch.setdefault(
                (src.name, src.kind, dst.name, dst.kind), set()
            ).update(reachable)
    if evidence is not None:
        evidence.finish()
    return relations


#: temporary dataset -> its possible origins, each with the IF/THEN/ELSE
#: branches of the step that wrote it there.
_TempOrigins = dict[str, list[tuple[_StoreRef, _Branch]]]


def _branches_exclusive(a: _Branch, b: _Branch) -> bool:
    """Whether *a* and *b* lie in opposite ``THEN``/``ELSE`` arms of the same
    ``IF`` block (so both steps cannot execute in the same job run)."""
    if not a or not b:
        return False
    arms_a: dict[str, str] = {}
    for seg in a:
        block, dot, arm = seg.rpartition(".")
        if dot and arm in ("THEN", "ELSE"):
            arms_a[block] = arm
    for seg in b:
        block, dot, arm = seg.rpartition(".")
        if dot and arm in ("THEN", "ELSE") and arms_a.get(block) not in (None, arm):
            return True
    return False


def _expand_temp_ins(
    temp_origins: _TempOrigins,
    io: _StepIO,
    step_branch: _Branch = (),
) -> list[_StoreRef]:
    expanded = list(io.ins)
    for temp in io.temp_ins:
        for ref, origin_branch in temp_origins.get(temp.key, ()):
            if not _branches_exclusive(origin_branch, step_branch):
                expanded.append(replace(ref, step_dd=temp.dd))
    return _dedupe_refs(expanded)


def _is_prefix(short: _Branch, long: _Branch) -> bool:
    return long[: len(short)] == short


def _forward_temp_origins(
    temp_origins: _TempOrigins,
    temp_outs: list[_TempDD],
    expanded_ins: list[_StoreRef],
    step: _StepSpec,
) -> None:
    """Record what *step* writes into each temporary dataset. It replaces
    the origins written on its own path (by a step that runs whenever it
    does or in a branch nested under it); origins from another branch (THEN
    vs ELSE, or a branch that may not have run) stay beside it, and so does
    everything when the step appends (``OPEN EXTEND``, ``DISP=MOD``)."""
    for temp in temp_outs:
        feeding = [ref for ref in expanded_ins if ref.fed_into(temp.written_from)]
        forwarded = [
            _StoreRef(
                ref.name,
                ref.kind,
                dd=ref.dd,
                fd=ref.fd,
                cics_file=ref.cics_file,
                dbd=ref.dbd,
                via_temp=temp.key,
                origin_step=ref.origin_step or step.name,
                origin_program=ref.origin_program or step.program,
            )
            for ref in feeding
        ]
        kept = [
            (ref, branch)
            for ref, branch in temp_origins.get(temp.key, ())
            if temp.append or not _is_prefix(step.branch, branch)
        ]
        merged = kept + [(ref, step.branch) for ref in _dedupe_refs(forwarded)]
        seen: set[tuple[str, str, str, str, str, str, _Branch]] = set()
        unique: list[tuple[_StoreRef, _Branch]] = []
        for ref, branch in merged:
            key = (
                ref.name,
                ref.kind,
                ref.dd,
                ref.fd,
                ref.via_temp,
                ref.step_dd,
                branch,
            )
            if key not in seen:
                seen.add(key)
                unique.append((ref, branch))
        temp_origins[temp.key] = unique[:MAX_TEMP_ORIGINS]


@dataclass
class _JobResult:
    """One job's batch derivation: its relations and the shared state
    that flows on to program derivation, the evidence patch and the cap
    warning, unioned into the scan's by :class:`_BatchMerge`."""

    relations: list[DataRelation]
    # edge -> the programs this job's steps emitted it for: one set per
    # edge instead of one 5-tuple per (edge, program), which was 1.5M tuples
    emitted_batch: dict[tuple[str, str, str, str], set[int]]
    batch_progs: set[int]
    # Each application step's reachable program set, for the field-flow
    # evidence patch in ``derive_relations`` (utility-only steps check no
    # evidence, so they are not recorded).
    step_scopes: dict[tuple[int, str], set[int]]
    # Field-evidence candidates this job collected.
    programs: set[int]
    candidates: set[tuple[str, str]]
    caps: _CapStats


def _derive_one_job(
    ctx: _Context,
    job_file_id: int,
    job_name: str,
    steps: list[_StepSpec],
) -> _JobResult:
    """One job's batch relations: its steps chained through the job's
    temporary datasets. Its own cap stats and field-evidence candidates,
    so they merge into the scan's afterwards; the caller restores
    ``ctx``'s shared collectors afterwards."""
    caps = _CapStats()
    saved_caps, ctx.caps = ctx.caps, caps
    fresh_pairs: _FieldPairs | None = None
    saved_pairs: _FieldPairs | None = None
    if isinstance(ctx.field_pairs, _FieldPairs):
        fresh_pairs = ctx.field_pairs.fresh()
        saved_pairs, ctx.field_pairs = ctx.field_pairs, fresh_pairs
    try:
        jcl_path = ctx.files[job_file_id].path
        temp_origins: _TempOrigins = {}
        relations: list[DataRelation] = []
        emitted_batch: dict[tuple[str, str, str, str], set[int]] = {}
        batch_progs: set[int] = set()
        step_scopes: dict[tuple[int, str], set[int]] = {}
        for step in steps:
            relations.extend(_aix_relations(ctx, job_file_id, job_name, step))
            if step.program in _SKIP_UTILITIES and not step.app_prog_ids:
                continue
            io = _gather_step_io(ctx, jcl_path, job_name, step)
            if step.app_prog_ids:
                step_scopes[(job_file_id, step.name)] = io.reachable
            batch_progs.update(io.reachable)
            expanded_ins = _expand_temp_ins(temp_origins, io, step.branch)
            _forward_temp_origins(temp_origins, io.temp_outs, expanded_ins, step)
            relations.extend(
                _emit_step_relations(
                    ctx,
                    job_file_id,
                    job_name,
                    step,
                    expanded_ins,
                    io,
                    emitted_batch,
                )
            )
        return _JobResult(
            relations,
            emitted_batch,
            batch_progs,
            step_scopes,
            fresh_pairs._programs if fresh_pairs else set(),
            fresh_pairs._candidates if fresh_pairs else set(),
            caps,
        )
    finally:
        ctx.caps = saved_caps
        if saved_pairs is not None:
            ctx.field_pairs = saved_pairs


class _BatchMerge:
    """The shared batch state, unioned from one job's result at a time."""

    def __init__(self, ctx: _Context) -> None:
        self._ctx = ctx
        self.relations: list[DataRelation] = []
        self.emitted_batch: dict[tuple[str, str, str, str], set[int]] = {}
        self.batch_progs: set[int] = set()
        self.step_scopes: dict[tuple[int, str], set[int]] = {}

    def absorb(self, part: _JobResult) -> None:
        self.relations.extend(part.relations)
        for key, progs in part.emitted_batch.items():
            self.emitted_batch.setdefault(key, set()).update(progs)
        self.batch_progs.update(part.batch_progs)
        self.step_scopes.update(part.step_scopes)
        self._ctx.caps.merge(part.caps)
        if isinstance(self._ctx.field_pairs, _FieldPairs):
            self._ctx.field_pairs._programs.update(part.programs)
            self._ctx.field_pairs._candidates.update(part.candidates)

    def result(
        self,
    ) -> tuple[
        list[DataRelation],
        dict[tuple[str, str, str, str], set[int]],
        set[int],
        dict[tuple[int, str], set[int]],
    ]:
        return self.relations, self.emitted_batch, self.batch_progs, self.step_scopes


def _derive_batch_relations(
    ctx: _Context,
) -> tuple[
    list[DataRelation],
    dict[tuple[str, str, str, str], set[int]],
    set[int],
    dict[tuple[int, str], set[int]],
]:
    merge = _BatchMerge(ctx)
    for (job_file_id, job_name), steps in _collect_job_steps(ctx).items():
        merge.absorb(_derive_one_job(ctx, job_file_id, job_name, steps))
    return merge.result()


def _emit_program_relations(
    ctx: _Context,
    info: RelationFile,
    scope: set[int],
    is_online: bool,
    extra: dict[str, Any],
    emitted_batch: dict[tuple[str, str, str, str], set[int]],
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
                ctx.caps.record(
                    program=True,
                    emitted=len(out),
                    dropped=[
                        (each.kind, other.kind)
                        for each in ins
                        for other in outs
                        if (each.name, each.kind) != (other.name, other.kind)
                    ][len(out) :],
                    via=VIA_PROGRAM,
                )
                return out
            if not is_online and info.id in emitted_batch.get(
                (src.name, src.kind, dst.name, dst.kind), ()
            ):
                continue
            field_ev = ctx.has_field_evidence(scope, src, dst)
            rel = DataRelation(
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
            out.append(rel)
    return out


def _derive_program_relations(
    ctx: _Context,
    emitted_batch: dict[tuple[str, str, str, str], set[int]],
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


def relation_key(
    rel: DataRelation,
) -> tuple[str, str, str, str, str, int, str, int, str, str]:
    """What makes two relations the same edge: the stores, who mediates it
    (program, job and step, with the files they come from: two job files may
    name the same job) and how."""
    return (
        rel.source_name,
        rel.source_kind,
        rel.target_name,
        rel.target_kind,
        rel.program,
        -1 if rel.program_file_id is None else rel.program_file_id,
        rel.job,
        -1 if rel.job_file_id is None else rel.job_file_id,
        rel.step,
        rel.via,
    )


def _dedupe_relations(relations: list[DataRelation]) -> list[DataRelation]:
    kept: dict[tuple[str, str, str, str, str, int, str, int, str, str], DataRelation]
    kept = {}
    for rel in relations:
        key = relation_key(rel)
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
            -1 if r.job_file_id is None else r.job_file_id,
            -1 if r.program_file_id is None else r.program_file_id,
        ),
    )


def segment_stores(
    files: dict[int, RelationFile], conns: list[RelationConn]
) -> set[str]:
    """The IMS segment store names the programs' DL/I calls use, as
    :func:`derive_relations` names them (``SEG``, ``DBD.SEG`` for a segment
    two DBDs define, ``SEG@PROGRAM`` for one no DBD resolves), whether or
    not a relation runs through them."""
    ctx = _Context(files, conns, {})
    found: set[str] = set()
    for c in conns:
        info = files.get(c.source_file_id)
        if (
            c.type == USES_IMS_SEGMENT
            and c.target_kind == "ims_segment"
            and info is not None
            and info.kind in _PROGRAM_KINDS
        ):
            found.add(_segment_store(ctx, c).name)
    return found


def derive_relations(
    files: dict[int, RelationFile],
    conns: list[RelationConn],
    field_pairs: dict[int, set[tuple[str, str]]] | _FieldPairs | None = None,
) -> list[DataRelation]:
    """Derive all dataflow relations from an in-memory scan snapshot."""
    ctx = _Context(files, conns, field_pairs or {})
    raw, step_scopes, batch_progs = _derive_relations(ctx)
    return _finish_derivation(ctx, raw, step_scopes, batch_progs)


def _finish_derivation(
    ctx: _Context,
    raw: list[DataRelation],
    step_scopes: dict[tuple[int, str], set[int]],
    batch_progs: set[int],
) -> list[DataRelation]:
    ctx.caps.log()
    if isinstance(ctx.field_pairs, _FieldPairs):
        resolved = ctx.field_pairs.resolve()
        if resolved:
            raw = _apply_field_evidence(ctx, raw, resolved, step_scopes, batch_progs)
    return _dedupe_relations(raw)


def _apply_field_evidence(
    ctx: _Context,
    raw: list[DataRelation],
    resolved: dict[int, set[tuple[str, str]]],
    step_scopes: dict[tuple[int, str], set[int]],
    batch_progs: set[int],
) -> list[DataRelation]:
    """Corroborate the relations checked during derivation with the
    resolved field flows: evidence raises confidence to 0.9 and marks
    the detail, as a second derivation with the pairs resolved would.
    ``DataRelation`` is frozen, so corroborated relations are replaced.
    The program scope of a relation is recovered from what derivation
    recorded: a step's reachable set, or a program's root scope."""
    by_pair: dict[tuple[str, str], set[int]] = {}
    for pid, pairs in resolved.items():
        for pair in pairs:
            by_pair.setdefault(pair, set()).add(pid)
    called_progs = {tgt for targets in ctx.calls.values() for tgt in targets}
    program_scopes: dict[int, set[int]] = {}

    def program_scope(fid: int) -> set[int]:
        if fid not in program_scopes:
            info = ctx.files[fid]
            is_root = bool(
                ctx.transactions.get(fid)
                or info.traits.get("cics")
                or info.traits.get("ims")
                or (fid not in called_progs and fid not in batch_progs)
            )
            program_scopes[fid] = ctx.callees_of([fid]) if is_root else {fid}
        return program_scopes[fid]

    def corroborated(rel: DataRelation) -> bool:
        if rel.via in (VIA_COBOL_SORT, VIA_BATCH_PROGRAM):
            scope = step_scopes.get((rel.job_file_id or -1, rel.step))
        elif rel.via == VIA_PROGRAM and rel.program_file_id is not None:
            scope = program_scope(rel.program_file_id)
        else:
            return False
        if not scope:
            return False
        src_keys = {k for k in (rel.detail.get("source_fd"), rel.source_name) if k}
        dst_keys = {k for k in (rel.detail.get("target_fd"), rel.target_name) if k}
        return any(
            scope & by_pair.get((sk, dk), frozenset())
            for sk in src_keys
            for dk in dst_keys
        )

    return [
        replace(
            rel,
            confidence=max(rel.confidence, 0.9),
            detail={**rel.detail, "field_evidence": True},
        )
        if corroborated(rel)
        else rel
        for rel in raw
    ]


def _derive_relations(
    ctx: _Context,
) -> tuple[list[DataRelation], dict[tuple[int, str], set[int]], set[int]]:
    batch_rels, emitted_batch, batch_progs, step_scopes = _derive_batch_relations(ctx)
    prog_rels = _derive_program_relations(ctx, emitted_batch, batch_progs)
    ddl_rels = _derive_ddl_relations(ctx)
    return [*batch_rels, *prog_rels, *ddl_rels], step_scopes, batch_progs


def write_relations(
    con: DbConnection,
) -> tuple[int, str | None]:
    """Derive and store ``data_relations`` from the ``files``, ``connections``
    and ``field_flows`` already in *con*, replacing any rows stored before.
    The outcome is recorded in the last ``scans`` row
    (:func:`relations_failed`), so a refresh retries a failed write.
    Returns ``(row_count, error)``."""
    count, error = _write_relations(con)
    _record_outcome(con, error)
    return count, error


#: What a scan records in ``scans.detail_json`` while its stored results
#: are still to be filled: the relations are derived only with the field
#: flows, so a scan stopped before its fill must not look complete.
RELATIONS_PENDING = "relations not yet derived: the stored results fill is still to run"


def mark_relations_pending(con: DbConnection) -> None:
    """Record that ``data_relations`` has not been derived yet for the
    last scan, so a reader brings the database up to date instead of
    trusting it. A successful :func:`write_relations` clears it."""
    _record_outcome(con, RELATIONS_PENDING)


#: The key of ``scans.detail_json`` that holds why no relation was stored.
RELATIONS_ERROR = "relations_error"


def _record_outcome(con: DbConnection, error: str | None) -> None:
    """Best effort, inside a savepoint: on PostgreSQL a failed statement
    aborts the whole transaction, so a failed update is rolled back to the
    savepoint and the scan's own rows still commit."""
    con.execute("SAVEPOINT relation_outcome")
    try:
        _set_outcome(con, error)
    except DB_ERRORS:
        log.debug("relation outcome not recorded", exc_info=True)
        con.execute("ROLLBACK TO SAVEPOINT relation_outcome")
    con.execute("RELEASE SAVEPOINT relation_outcome")


def _set_outcome(con: DbConnection, error: str | None) -> None:
    """Record *error* (or clear the one recorded) in the last ``scans`` row."""
    row = con.execute(
        "SELECT id, detail_json FROM scans ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return
    detail = _parse_json_dict(row[1])
    if error:
        detail[RELATIONS_ERROR] = error
    elif RELATIONS_ERROR not in detail:
        return
    else:
        del detail[RELATIONS_ERROR]
    con.execute(
        "UPDATE scans SET detail_json = ? WHERE id = ?",
        (json.dumps(detail, sort_keys=True), row[0]),
    )


#: What a rewrite records before it replaces the rows; its own commit
#: clears it, so a rewrite that never commits leaves the scan marked failed.
REWRITE_PENDING = "relation rewrite did not finish"


def relations_failed(detail_json: str | None) -> bool:
    """Whether the scan whose ``scans.detail_json`` is *detail_json* could
    not store its dataflow relations."""
    return bool(_parse_json_dict(detail_json).get(RELATIONS_ERROR))


def _has_table(con: DbConnection) -> bool:
    return has_table(con, "data_relations")


def _relation_rows(rels: list[DataRelation]) -> list[tuple[object, ...]]:
    """The ``data_relations`` rows of *rels*, serializing each distinct
    ``detail`` once: a million relations share a couple of thousand detail
    dicts (empty for most, a few keys for the rest)."""
    details: dict[tuple[tuple[str, object], ...], str] = {}
    rows: list[tuple[object, ...]] = []
    for r in rels:
        detail = r.detail
        if detail:
            try:
                key = tuple(sorted(detail.items()))
                text = details.get(key)
            except TypeError:  # an unhashable value: serialize it as it is
                text = json.dumps(detail, sort_keys=True)
            else:
                if text is None:
                    text = json.dumps(detail, sort_keys=True)
                    details[key] = text
        else:
            text = "{}"
        rows.append(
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
                text,
            )
        )
    return rows


def _write_relations(
    con: DbConnection,
) -> tuple[int, str | None]:
    pg = is_postgres(con)
    if pg:
        # a failed CREATE aborts a PostgreSQL transaction: roll back to here
        con.execute("SAVEPOINT relation_schema")
    try:
        # SQLite's executescript commits first: only where the table is missing
        if not _has_table(con):
            exec_script(con, SCHEMA_FIRST)
    except DB_ERRORS as exc:
        if pg:
            con.execute("ROLLBACK TO SAVEPOINT relation_schema")
            con.execute("RELEASE SAVEPOINT relation_schema")
        return 0, f"{type(exc).__name__}: {exc}"[:500]
    if pg:
        con.execute("RELEASE SAVEPOINT relation_schema")
    con.execute("SAVEPOINT data_relations")
    try:
        _drop_deferred_indexes(con)
        con.execute("DELETE FROM data_relations")
        files, conns, field_pairs = _load_snapshot(con)
        rels = derive_relations(files, conns, field_pairs)
        with _bulk_cache(con):
            con.executemany(
                "INSERT INTO data_relations (source_name, source_kind, target_name,"
                " target_kind, program, program_file_id, job, job_file_id, step,"
                " via, confidence, detail_json)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                _relation_rows(rels),
            )
            create_deferred_indexes(con)
    except Exception as exc:  # keep files, connections, flows and metrics intact
        if con.in_transaction:
            con.execute("ROLLBACK TO SAVEPOINT data_relations")
            con.execute("RELEASE SAVEPOINT data_relations")
        return 0, f"{type(exc).__name__}: {exc}"[:500]
    con.execute("RELEASE SAVEPOINT data_relations")
    return len(rels), None


def carry_relations(con: DbConnection, previous: Path) -> int | None:
    """Copy the ``data_relations`` rows of the database at *previous*
    into *con*, remapping program and job file ids through the previous
    files' paths. The caller has checked the relations input fingerprint
    (files, connections and the carried ``field_flows``) still matches.
    Returns the rows stored, or None when the carry failed: the table it
    created is dropped, so the caller derives with :func:`write_relations`."""
    if not derived.attach_previous(con, previous):
        return None
    try:
        if not _has_table(con):
            exec_script(con, SCHEMA_FIRST)
        con.execute("SAVEPOINT relations_carry")
        try:
            count = derived.carry_table(con, "data_relations")
            create_deferred_indexes(con)
        except Exception:
            con.execute("ROLLBACK TO SAVEPOINT relations_carry")
            con.execute("RELEASE SAVEPOINT relations_carry")
            raise
        con.execute("RELEASE SAVEPOINT relations_carry")
        con.commit()
    except Exception:
        log.debug("relations not carried from %s", previous, exc_info=True)
        for statement in (
            "DROP INDEX IF EXISTS ix_data_relations_job",
            "DROP INDEX IF EXISTS ix_data_relations_program",
            "DROP INDEX IF EXISTS ix_data_relations_target",
            "DROP INDEX IF EXISTS ix_data_relations_source",
            "DROP TABLE IF EXISTS data_relations",
        ):
            try:
                con.execute(statement)
            except DB_ERRORS:
                pass
        con.commit()
        return None
    finally:
        derived.detach_previous(con)
    return count


def rewrite_relations(
    db_path: Path | str, *, run_id: str | None = None
) -> tuple[int, str | None] | None:
    """:func:`write_relations` on the database at *db_path*, for a caller
    that changed what they are derived from after the scan (the scan's own
    field flows go in with their relations: ``results.write_tables``). A
    pending mark (:data:`REWRITE_PENDING`) is committed first and cleared in
    the transaction that replaces the rows, so a rewrite that cannot commit
    leaves the scan marked failed and refresh scans again. With *run_id* a
    database whose last scan is another run's is left alone: None.
    Returns ``(row_count, error)``."""
    try:
        con = scan_db.connect(db_path, timeout=30.0)
    except DB_ERRORS as exc:
        return 0, f"{type(exc).__name__}: {exc}"[:500]
    try:
        _begin_write(con)
        if run_id is not None and not scanned_by(con, run_id):
            con.rollback()
            return None
        _set_outcome(con, REWRITE_PENDING)
        con.commit()
        _begin_write(con)
        count, error = _write_relations(con)
        _set_outcome(con, error)
        con.commit()
    except DB_ERRORS as exc:
        return 0, f"{type(exc).__name__}: {exc}"[:500]
    finally:
        con.close()
    return count, error


def _begin_write(con: DbConnection) -> None:
    """Start a write transaction: SQLite's takes the write lock at once
    (``BEGIN IMMEDIATE``); psycopg opens one with the next statement."""
    if not is_postgres(con):
        con.execute("BEGIN IMMEDIATE")


#: The key of ``scans.detail_json`` that names the scan run (a fresh token
#: per run): what a step after the database is published checks, so it never
#: writes into a later scan's database.
RUN_ID = "run_id"


def scanned_by(con: DbConnection, run_id: str) -> bool:
    """Whether the last scan stored in *con* is the run *run_id*."""
    row = con.execute(
        "SELECT detail_json FROM scans ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return row is not None and _parse_json_dict(row[0]).get(RUN_ID) == run_id


def load_relations(con: DbConnection) -> list[DataRelation]:
    """Read all stored ``data_relations`` rows from *con* (``[]`` when absent)."""
    if not _has_table(con):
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


def list_stores(con: DbConnection) -> list[tuple[str, str]]:
    """Every distinct ``(name, kind)`` participating in ``data_relations``."""
    if not _has_table(con):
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
    """The (name, kind) key *store_name* asks for. Names match without
    regard to case, so an unresolved ``SEG@app1/W.cbl`` store keeps its
    path's case when asked for as typed or in capitals; a store spelled
    exactly as asked wins over one differing only by case."""
    wanted = jcl_api.dataset_key(store_name.strip().upper())
    raw = store_name.strip().upper()
    stores: set[tuple[str, str]] = set()
    for r in relations:
        stores.add((r.source_name, r.source_kind))
        stores.add((r.target_name, r.target_kind))
    typed = store_name.strip()
    if store_kind:
        name = wanted if store_kind in (STORE_DATASET, STORE_VSAM) else raw
        same = _case_hits(stores, typed, name, store_kind)
        return same[0] if same else (name, store_kind)
    for candidate in (raw, wanted):
        hits = _case_hits(stores, typed, candidate, None)
        if hits:
            return hits[0]
    return wanted, STORE_DATASET


def _case_hits(
    stores: set[tuple[str, str]], typed: str, upper: str, kind: str | None
) -> list[tuple[str, str]]:
    """Stores named *upper* in any case (of *kind*, when given), the one
    spelled exactly as *typed* first: ``SEG@app/W.cbl`` and ``SEG@APP/W.cbl``
    are two program files on a case-sensitive file system."""
    hits = sorted(s for s in stores if s[0].upper() == upper and kind in (None, s[1]))
    return sorted(hits, key=lambda s: s[0] != typed)


def _components(
    edges: Iterable[tuple[tuple[str, str], tuple[str, str]]],
) -> dict[tuple[str, str], int]:
    """Strongly connected component of each node of the directed *edges*
    (Tarjan, iterative): two nodes share one when each reaches the other."""
    adj: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    for a, b in edges:
        adj[a].append(b)
        adj.setdefault(b, [])
    index: dict[tuple[str, str], int] = {}
    low: dict[tuple[str, str], int] = {}
    comp: dict[tuple[str, str], int] = {}
    stack: list[tuple[str, str]] = []
    on_stack: set[tuple[str, str]] = set()
    for root in adj:
        if root in index:
            continue
        work = [(root, 0)]
        while work:
            node, i = work.pop()
            if i == 0:
                index[node] = low[node] = len(index)
                stack.append(node)
                on_stack.add(node)
            if i < len(adj[node]):
                work.append((node, i + 1))
                nxt = adj[node][i]
                if nxt not in index:
                    work.append((nxt, 0))
                elif nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
                continue
            if low[node] == index[node]:
                _pop_component(node, index[node], stack, on_stack, comp)
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
    return comp


def _pop_component(
    node: tuple[str, str],
    comp_id: int,
    stack: list[tuple[str, str]],
    on_stack: set[tuple[str, str]],
    comp: dict[tuple[str, str], int],
) -> None:
    while True:
        member = stack.pop()
        on_stack.discard(member)
        comp[member] = comp_id
        if member == node:
            return


def _bfs_direction(
    start: tuple[str, str],
    adj: dict[tuple[str, str], list[DataRelation]],
    *,
    upstream: bool,
    max_depth: int,
) -> tuple[list[LineageNode], list[DataRelation], list[tuple[str, str]]]:
    """Stores reached from *start* within *max_depth* hops, the edges walked
    and the cycles among them. A store reached twice is expanded once (that
    ends the walk); an edge back to a visited store is a cycle only when
    the two stores reach each other (a DAG that branches and joins again,
    ``A->B``, ``A->C``, ``C->B``, has none)."""
    depths: dict[tuple[str, str], int] = {start: 0}
    queue: deque[tuple[str, str]] = deque([start])
    edges: list[DataRelation] = []
    seen_edges: set[int] = set()
    revisits: list[DataRelation] = []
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
                revisits.append(rel)
                continue
            depths[nxt] = cur_depth + 1
            queue.append(nxt)
    comp = _components(
        ((r.source_name, r.source_kind), (r.target_name, r.target_kind)) for r in edges
    )
    cycles: list[tuple[str, str]] = []
    for rel in revisits:
        src = (rel.source_name, rel.source_kind)
        dst = (rel.target_name, rel.target_kind)
        pair = (rel.source_name, rel.target_name)
        if (src == dst or comp.get(src) == comp.get(dst)) and pair not in cycles:
            cycles.append(pair)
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
    con: DbConnection,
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
