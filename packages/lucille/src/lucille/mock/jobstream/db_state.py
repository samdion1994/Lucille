"""Shared persistent DB2 (SQLite) and IMS/DL/I state for `lu mock job` and `lu mock app`.

Manages:
- Discovery and loading of DB2 DDL (`.sql`/`.ddl`), DB2 seed fixtures (`.json`/`.csv`),
  IMS DBD (`.dbd`), IMS PSB (`.psb`), and IMS initial segment dumps (`.seg`).
- Persistent `Db2SqliteEngine` and `DliDatabase` state across steps of a job and across
  jobs of an application (carried in `catalog/.lucille-mock-db2.sqlite` and
  `catalog/.lucille-mock-ims/<DBD>.seg`).
- Step-scoped composite broker (`StepBroker`) routing `SQL` requests to DB2 and `CICS`/`DLI`
  wire requests to `ImsBatchTask`, with commit on clean exit and rollback on abend/failure.
- End-of-job deterministic table (`DB2.<TABLE>.json`) and segment (`IMS.<DBD>.seg`)
  snapshots and diffs for `--record` / `--expected` / `lu mock app diff`.
- Static DB2 table and IMS DBD read/write lineage extraction for `app init` job ordering.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.core.lines import blank_jcl_records
from lucille.core.source_io import read_source
from lucille.defs.api import (
    ProgramSpecificationBlock,
    parse_dbd,
    parse_ddl,
    parse_psb,
)
from lucille.jcl.api import IMS_LAUNCHERS, launched_programs
from lucille.mock.runtime.broker import BrokerHandler, BrokerRequest, BrokerResponse
from lucille.mock.runtime.db2_sqlite import (
    Db2SqliteEngine,
    SeedError,
    UnsupportedDdl,
    declared_cursors,
    diff_table_snapshots,
)
from lucille.mock.runtime.dli_store import (
    DliDatabase,
    diff_segment_dumps,
    dump_segments_bytes,
)

logger = logging.getLogger(__name__)

#: Carried persistent DB2 SQLite database file inside a carry/catalog folder.
CARRY_DB2_FILE = ".lucille-mock-db2.sqlite"
#: Carried persistent IMS segment dumps directory inside a carry/catalog folder.
CARRY_IMS_DIR = ".lucille-mock-ims"
#: Internal carry entries that are never treated as user datasets.
CARRY_INTERNAL_NAMES = frozenset(
    {".lucille-mock-layouts.json", CARRY_DB2_FILE, CARRY_IMS_DIR}
)

DDL_SUFFIXES = frozenset({".sql", ".ddl"})
SEED_SUFFIXES = frozenset({".json", ".csv"})
DBD_SUFFIXES = frozenset({".dbd"})
PSB_SUFFIXES = frozenset({".psb"})
IMS_DATA_SUFFIXES = frozenset({".seg"})

#: Static CALL targets handled by real IMS batch wire (`splicer.dli_wire`).
IMS_CALL_TARGETS = frozenset({"CBLTDLI", "CEETDLI", "CEE3ABD", "ILBOABN0"})

_SKIP_DIRS = frozenset(
    {".git", ".lucille", ".mockymock", "__pycache__", "node_modules", ".venv"}
)
_SYSTEM_SQL_TABLES = frozenset({"SYSIBM.SYSDUMMY1", "SYSDUMMY1"})
_SQL_COMMENT_RE = re.compile(r"/\*.*?\*/|--[^\n]*", re.DOTALL)
_WRITE_TARGET_RE = re.compile(
    r"^\s*(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM|DELETE|MERGE\s+INTO)\s+"
    r"([A-Za-z0-9_#$@\"-]+(?:\.[A-Za-z0-9_#$@\"-]+)?)",
    re.IGNORECASE,
)


def db2_snapshot_name(table: str) -> str:
    """Canonical expected/report filename for a DB2 table snapshot."""
    return f"DB2.{table.upper()}.json"


def ims_snapshot_name(dbd: str) -> str:
    """Canonical expected/report filename for an IMS database snapshot."""
    return f"IMS.{dbd.upper()}.seg"


def is_db_snapshot_name(name: str) -> bool:
    """Whether *name* is a DB2 table or IMS database snapshot filename."""
    upper = name.upper()
    return (upper.startswith("DB2.") and upper.endswith(".JSON")) or (
        upper.startswith("IMS.") and upper.endswith(".SEG")
    )


@dataclass(frozen=True)
class ImsStepInfo:
    """Parsed IMS batch region metadata from a `DFSRRC00`/`DFSRRC02` JCL step."""

    program: str
    region_type: str
    psb_name: str


def ims_step_info(step: Any) -> ImsStepInfo | None:
    """Extract `(program, region_type, psb_name)` for an IMS batch step, or None."""
    program = (getattr(step, "program", None) or "").upper()
    if program not in IMS_LAUNCHERS:
        return None
    found: list[Any] = []
    if hasattr(step, "launched"):
        found = [p for p in step.launched() if getattr(p, "via", None) == "PARM"]
    else:
        parm = getattr(step, "parm", None)
        found = [p for p in launched_programs(program, parm=parm) if p.via == "PARM"]
    if len(found) != 1:
        return None
    entry = found[0]
    prog_name = str(entry.name).upper()
    region = str(getattr(entry, "region", None) or "DLI").upper()
    psb = str(getattr(entry, "psb", None) or prog_name).upper()
    return ImsStepInfo(program=prog_name, region_type=region, psb_name=psb)


def _keep_walk_dir(parent: Path, name: str, skip: Sequence[Path]) -> bool:
    if name in _SKIP_DIRS or name.startswith("."):
        return False
    if not skip:
        return True
    try:
        resolved = (parent / name).resolve()
    except OSError:
        return False
    return not any(resolved.is_relative_to(s) for s in skip)


def _walk_matching(
    folder: Path, suffixes: frozenset[str], skip: Sequence[Path] = ()
) -> list[Path]:
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(folder):
        dp = Path(dirpath)
        dirnames[:] = [d for d in sorted(dirnames) if _keep_walk_dir(dp, d, skip)]
        for name in sorted(filenames):
            p = dp / name
            if p.suffix.lower() in suffixes and p.is_file():
                found.append(p)
    return found


def collect_files(
    paths: Sequence[Path], suffixes: frozenset[str]
) -> tuple[list[Path], list[str]]:
    """Collect files from explicit file/directory *paths*, reporting missing paths."""
    files: list[Path] = []
    problems: list[str] = []
    seen: set[Path] = set()
    for raw in paths:
        if not raw.exists():
            problems.append(f"{raw}: no such file or directory")
            continue
        candidates = [raw] if raw.is_file() else _walk_matching(raw, suffixes)
        for item in candidates:
            resolved = item.resolve()
            if resolved not in seen:
                seen.add(resolved)
                files.append(item)
    return files, problems


def looks_like_db2_ddl(path: Path) -> bool:
    """True when *path* parses as DB2 DDL declaring at least one table."""
    try:
        parsed = parse_ddl(read_source(path))
    except (OSError, ValueError):
        return False
    return bool(parsed.tables)


def _looks_like_dbd(path: Path) -> bool:
    try:
        parsed = parse_dbd(blank_jcl_records(read_source(path)))
    except (OSError, ValueError):
        return False
    return bool(parsed.databases)


def _looks_like_psb(path: Path) -> bool:
    try:
        parsed = parse_psb(blank_jcl_records(read_source(path)))
    except (OSError, ValueError):
        return False
    return bool(parsed.psbs)


def discover_db_definitions(
    root: Path,
    *,
    ddl: Sequence[Path] | None = None,
    dbd: Sequence[Path] | None = None,
    psb: Sequence[Path] | None = None,
    exclude: Sequence[Path] = (),
) -> tuple[list[Path], list[Path], list[Path]]:
    """Discover DB2 DDL files, IMS DBD folders, and IMS PSB folders under *root*.

    Explicitly provided sequences replace discovery for that kind.
    """
    skip = [p.resolve() for p in exclude]
    want_ddl = ddl is None
    want_dbd = dbd is None
    want_psb = psb is None
    if not (want_ddl or want_dbd or want_psb):
        return list(ddl or ()), list(dbd or ()), list(psb or ())
    found_ddl: list[Path] = []
    dbd_dirs: dict[Path, None] = {}
    psb_dirs: dict[Path, None] = {}
    target_suffixes = (
        (DDL_SUFFIXES if want_ddl else frozenset())
        | (DBD_SUFFIXES if want_dbd else frozenset())
        | (PSB_SUFFIXES if want_psb else frozenset())
    )
    for path in _walk_matching(root, target_suffixes, skip):
        suffix = path.suffix.lower()
        if want_ddl and suffix in DDL_SUFFIXES and looks_like_db2_ddl(path):
            found_ddl.append(path)
        elif want_dbd and suffix in DBD_SUFFIXES and _looks_like_dbd(path):
            dbd_dirs.setdefault(path.parent, None)
        elif want_psb and suffix in PSB_SUFFIXES and _looks_like_psb(path):
            psb_dirs.setdefault(path.parent, None)
    return (
        list(ddl) if ddl is not None else found_ddl,
        list(dbd) if dbd is not None else list(dbd_dirs),
        list(psb) if psb is not None else list(psb_dirs),
    )


# -- static DB2 / IMS read-write lineage --------------------------------------


def _normalize_sql_table(name: str) -> str:
    return name.strip().replace('"', "").upper()


def _sql_statement_access(
    sql_text: str, raw_tables: Sequence[str]
) -> tuple[set[str], set[str]]:
    """Classify referenced SQL tables into `(reads, writes)` for one EXEC SQL."""
    cleaned = _SQL_COMMENT_RE.sub(" ", sql_text).strip()
    tables = [
        _normalize_sql_table(t)
        for t in raw_tables
        if _normalize_sql_table(t) not in _SYSTEM_SQL_TABLES
    ]
    if not tables and not cleaned:
        return set(), set()
    match = _WRITE_TARGET_RE.match(cleaned)
    if match is not None:
        target = _normalize_sql_table(match.group(1))
        writes = {target} if target not in _SYSTEM_SQL_TABLES else set()
        reads = {t for t in tables if t != target}
        return reads, writes
    upper = cleaned.upper()
    if upper.startswith(("SELECT", "DECLARE", "WITH")):
        return set(tables), set()
    return set(), set()


def db2_table_access(
    source: Path, copybook_paths: Sequence[Path], expanded_fn: Callable[..., str]
) -> tuple[list[str], list[str]]:
    """`(reads, writes)` DB2 table names extracted from *source*'s EXEC SQL."""
    from lucille.cobol import parse_cobol

    try:
        text = read_source(source)
        expanded = expanded_fn(text, source, [str(p) for p in copybook_paths])
        ast = parse_cobol(expanded, filename=source.name).ast
    except Exception:  # noqa: BLE001 - unparseable program yields no DB2 lineage
        logger.debug("cannot parse %s for DB2 lineage", source, exc_info=True)
        return [], []
    if ast is None:
        return [], []
    reads: set[str] = set()
    writes: set[str] = set()
    for node in ast.find_all_by_type("ExecSQLStatement"):
        r, w = _sql_statement_access(
            str(getattr(node, "sql_text", "") or ""),
            getattr(node, "tables", None) or (),
        )
        reads |= r
        writes |= w
    return sorted(reads), sorted(writes)


def load_psbs(psb_paths: Sequence[Path]) -> dict[str, ProgramSpecificationBlock]:
    """Parse all PSB definitions under *psb_paths* (best-effort for mapping)."""
    files, _ = collect_files(psb_paths, PSB_SUFFIXES)
    out: dict[str, ProgramSpecificationBlock] = {}
    for path in files:
        try:
            report = parse_psb(blank_jcl_records(read_source(path)))
        except (OSError, ValueError):
            continue
        for psb in report.psbs:
            if psb.name:
                out[psb.name.upper()] = psb
    return out


def ims_psb_access(psb: ProgramSpecificationBlock) -> tuple[list[str], list[str]]:
    """`(reads, writes)` IMS DBD names derived from *psb*'s DB PCB PROCOPTs."""
    reads: set[str] = set()
    writes: set[str] = set()
    for pcb in psb.pcbs:
        if (pcb.type or "").upper() != "DB" or not pcb.dbdname:
            continue
        dbd = pcb.dbdname.upper()
        procopts = {(pcb.procopt or "A").upper()} | {
            (s.procopt or "").upper() for s in pcb.sensitive_segments if s.procopt
        }
        combined = "".join(procopts)
        if any(ch in combined for ch in "IRDAL"):
            writes.add(dbd)
        if any(ch in combined for ch in "GARD") or not combined:
            reads.add(dbd)
    return sorted(reads), sorted(writes)


# -- step broker & persistent job DB state ------------------------------------


class StepBroker:
    """Composite step broker dispatching `SQL` to DB2 and `CICS`/`DLI` to IMS."""

    def __init__(
        self,
        sql_handler: BrokerHandler | None = None,
        ims_task: BrokerHandler | None = None,
    ) -> None:
        self.sql_handler = sql_handler
        self.ims_task = ims_task

    def handle(self, request: BrokerRequest) -> BrokerResponse:
        if request.category.upper() == "SQL" and self.sql_handler is not None:
            return self.sql_handler.handle(request)
        if self.ims_task is not None:
            return self.ims_task.handle(request)
        if self.sql_handler is not None:
            return self.sql_handler.handle(request)
        return BrokerResponse(
            seq=request.seq,
            status="-901",
            fields={
                "SQLCODE": "-901",
                "SQLSTATE": "58004",
                "SQLERRMC": f"no broker handler for category {request.category}",
            },
        )


@dataclass
class StepDbContext:
    """Per-step live DB2 / IMS state created before running a COBOL step."""

    use_db2: bool = False
    use_ims: bool = False
    ims_info: ImsStepInfo | None = None
    ims_psb: ProgramSpecificationBlock | None = None
    ims_task: Any | None = None
    gap: str | None = None


@dataclass
class JobDbState:
    """Shared DB2 SQLite and IMS DL/I state for one `JobRun`."""

    work_dir: Path
    db2_engine: Db2SqliteEngine | None = None
    db2_path: Path | None = None
    ims_databases: dict[str, DliDatabase] = field(default_factory=dict)
    ims_psbs: dict[str, ProgramSpecificationBlock] = field(default_factory=dict)
    db2_written: dict[str, None] = field(default_factory=dict)
    ims_written: dict[str, None] = field(default_factory=dict)
    gaps: list[str] = field(default_factory=list)

    @property
    def has_db2(self) -> bool:
        return self.db2_engine is not None

    @property
    def has_ims(self) -> bool:
        return bool(self.ims_databases or self.ims_psbs)

    def close(self) -> None:
        if self.db2_engine is not None:
            self.db2_engine.close()
            self.db2_engine = None

    @classmethod
    def open(
        cls,
        work_dir: Path,
        data_dir: Path,
        *,
        ddl_paths: Sequence[Path] = (),
        db_seed_paths: Sequence[Path] = (),
        dbd_paths: Sequence[Path] = (),
        psb_paths: Sequence[Path] = (),
        ims_data_paths: Sequence[Path] = (),
    ) -> JobDbState:
        """Initialize persistent DB2 and IMS state for one job run."""
        state = cls(work_dir=work_dir)
        state._init_db2(data_dir, ddl_paths, db_seed_paths)
        state._init_ims(data_dir, dbd_paths, psb_paths, ims_data_paths)
        return state

    # -- DB2 init -------------------------------------------------------------

    def _init_db2(
        self,
        data_dir: Path,
        ddl_paths: Sequence[Path],
        db_seed_paths: Sequence[Path],
    ) -> None:
        if not ddl_paths and not db_seed_paths:
            return
        if db_seed_paths and not ddl_paths:
            self.gaps.append(
                "DB2 --db-seed was provided without --ddl (cannot load seed rows without a schema)"
            )
            return
        ddl_files, problems = collect_files(ddl_paths, DDL_SUFFIXES)
        if problems:
            self.gaps.extend(f"DB2 DDL: {p}" for p in problems)
            return
        if not ddl_files:
            self.gaps.append("DB2 --ddl matched no .sql/.ddl files")
            return
        db_path = self.work_dir / "db2.sqlite"
        carried = data_dir / CARRY_DB2_FILE
        is_carried = carried.is_file()
        if is_carried:
            shutil.copyfile(carried, db_path)
        engine = Db2SqliteEngine(db_path=db_path)
        try:
            for ddl_file in ddl_files:
                engine.load_ddl(ddl_file, if_not_exists=True)
            if not is_carried and db_seed_paths:
                self._load_db2_seeds(engine, db_seed_paths)
            engine.commit()
        except (UnsupportedDdl, SeedError, sqlite3.Error, ValueError, OSError) as exc:
            engine.close()
            self.gaps.append(f"DB2 initialization failed: {exc}")
            return
        self.db2_engine = engine
        self.db2_path = db_path

    def _load_db2_seeds(
        self, engine: Db2SqliteEngine, seed_paths: Sequence[Path]
    ) -> None:
        seed_files, problems = collect_files(seed_paths, SEED_SUFFIXES)
        if problems:
            raise ValueError("; ".join(problems))
        for seed_file in seed_files:
            if seed_file.suffix.lower() == ".json":
                self._seed_one_json(engine, seed_file)
            else:
                engine.seed_csv(seed_file.stem.upper(), seed_file)

    @staticmethod
    def _seed_one_json(engine: Db2SqliteEngine, seed_file: Path) -> None:
        payload = json.loads(seed_file.read_text(encoding="utf-8"))
        if isinstance(payload, list):
            stem = seed_file.stem.upper()
            table = stem[4:] if stem.startswith("DB2.") else stem
            engine.seed_rows(table, payload)
        else:
            engine.seed_json(seed_file)

    # -- IMS init -------------------------------------------------------------

    def _init_ims(
        self,
        data_dir: Path,
        dbd_paths: Sequence[Path],
        psb_paths: Sequence[Path],
        ims_data_paths: Sequence[Path],
    ) -> None:
        if not dbd_paths and not psb_paths and not ims_data_paths:
            return
        if ims_data_paths and not dbd_paths:
            self.gaps.append("IMS --ims-data was provided without --dbd")
            return
        self._load_dbds(dbd_paths)
        self._load_psbs(psb_paths)
        if self.gaps:
            return
        carried_dir = data_dir / CARRY_IMS_DIR
        if carried_dir.is_dir():
            self._load_carried_ims(carried_dir)
        elif ims_data_paths:
            self._load_ims_seeds(ims_data_paths)

    def _load_dbds(self, dbd_paths: Sequence[Path]) -> None:
        if not dbd_paths:
            return
        files, problems = collect_files(dbd_paths, DBD_SUFFIXES)
        if problems:
            self.gaps.extend(f"IMS DBD: {p}" for p in problems)
            return
        for path in files:
            try:
                report = parse_dbd(blank_jcl_records(read_source(path)))
            except (OSError, ValueError) as exc:
                self.gaps.append(f"IMS DBD {path.name}: {exc}")
                return
            for db in report.databases:
                self.ims_databases[db.name.upper()] = DliDatabase.from_dbd(db)

    def _load_psbs(self, psb_paths: Sequence[Path]) -> None:
        if not psb_paths:
            return
        files, problems = collect_files(psb_paths, PSB_SUFFIXES)
        if problems:
            self.gaps.extend(f"IMS PSB: {p}" for p in problems)
            return
        for path in files:
            try:
                report = parse_psb(blank_jcl_records(read_source(path)))
            except (OSError, ValueError) as exc:
                self.gaps.append(f"IMS PSB {path.name}: {exc}")
                return
            for psb in report.psbs:
                if psb.name:
                    self.ims_psbs[psb.name.upper()] = psb

    def _load_carried_ims(self, carried_dir: Path) -> None:
        for dbd_name, db in sorted(self.ims_databases.items()):
            seg_path = carried_dir / f"{dbd_name}.seg"
            if not seg_path.is_file():
                continue
            problems = db.load_segments(seg_path.read_bytes().split(b"\n"))
            if problems:
                self.gaps.append(
                    f"carried IMS database {dbd_name}: {'; '.join(problems)}"
                )

    def _load_ims_seeds(self, ims_data_paths: Sequence[Path]) -> None:
        files, problems = collect_files(ims_data_paths, IMS_DATA_SUFFIXES)
        if problems:
            self.gaps.extend(f"IMS data: {p}" for p in problems)
            return
        for path in files:
            stem = path.stem.upper()
            dbd_name = stem[4:] if stem.startswith("IMS.") else stem
            db = self.ims_databases.get(dbd_name)
            if db is None:
                self.gaps.append(
                    f"IMS data {path.name}: no DBD named {dbd_name} under --dbd"
                )
                return
            errors = db.load_segments(path.read_bytes().split(b"\n"))
            if errors:
                self.gaps.append(f"IMS data {path.name}: {'; '.join(errors)}")

    # -- per-step lifecycle ---------------------------------------------------

    def plan_step(self, step_name: str, step: Any, cut_text: str) -> StepDbContext:
        """Determine whether a COBOL step uses real DB2 and/or real IMS."""
        ctx = StepDbContext()
        if self.has_db2 and _cut_has_sql_mock(cut_text):
            ctx.use_db2 = True
        info = ims_step_info(step)
        if info is not None and self.has_ims:
            ctx.ims_info = info
            gap = self._resolve_step_ims(step_name, info, ctx)
            if gap is not None:
                ctx.gap = gap
        return ctx

    def _resolve_step_ims(
        self, step_name: str, info: ImsStepInfo, ctx: StepDbContext
    ) -> str | None:
        psb = self.ims_psbs.get(info.psb_name)
        if psb is None:
            return (
                f"step {step_name}: IMS PSB {info.psb_name} not found "
                "(provide its .psb via --psb)"
            )
        for pcb in psb.pcbs:
            if (pcb.type or "").upper() != "DB" or not pcb.dbdname:
                continue
            dbd_name = pcb.dbdname.upper()
            if dbd_name not in self.ims_databases:
                return (
                    f"step {step_name}: IMS DBD {dbd_name} (referenced by PSB "
                    f"{info.psb_name}) not found (provide its .dbd via --dbd)"
                )
        ctx.ims_psb = psb
        ctx.use_ims = True
        return None

    def make_prepare_broker(
        self, program: str, ctx: StepDbContext
    ) -> Callable[[Any], StepBroker]:
        """Return a `RunSuiteRequest.prepare_broker` factory for *ctx*."""
        if ctx.use_db2 and self.db2_engine is not None:
            self.db2_engine.begin_step()
            self.db2_engine.reset_step_tracking()

        def prepare(checked: Any) -> StepBroker:
            sql_handler = None
            ims_task = None
            if ctx.use_db2 and self.db2_engine is not None:
                from lucille.mock.engine.real_sql import build_shared_sql_handler

                cursors = declared_cursors(checked.lines or [])
                sql_handler = build_shared_sql_handler(self.db2_engine, cursors=cursors)
            if ctx.use_ims and ctx.ims_psb is not None and ctx.ims_info is not None:
                from lucille.mock.engine.ims_chain import ims_entry_using
                from lucille.mock.runtime.ims_wire import ImsBatchTask

                ast = (
                    checked.parse_result.ast
                    if checked.parse_result is not None
                    else None
                )
                has_io_pcb = ctx.ims_info.region_type.upper() == "BMP" or bool(
                    getattr(ctx.ims_psb, "cmpat", False)
                )
                expected_pcbs = (1 if has_io_pcb else 0) + len(
                    getattr(ctx.ims_psb, "pcbs", ()) or ()
                )
                using = (
                    ims_entry_using(ast, expected_count=expected_pcbs)
                    if ast is not None
                    else ()
                )
                ims_task = ImsBatchTask(
                    program,
                    ctx.ims_psb,
                    self.ims_databases,
                    region_type=ctx.ims_info.region_type,
                    using=using,
                )
                ctx.ims_task = ims_task
            return StepBroker(sql_handler=sql_handler, ims_task=ims_task)

        return prepare

    def finalize_step(self, ctx: StepDbContext, result: Any) -> None:
        """Apply IMS abend/gap checks, commit or rollback, and record lineage."""
        ims_task = ctx.ims_task
        if ims_task is not None:
            ims_task.ended()
            if ims_task.abend_code:
                result.status = "abended"
                detail = f"IMS abend {ims_task.abend_code}"
                if ims_task.abend_detail:
                    detail += f" ({ims_task.abend_detail})"
                result.detail = detail
            elif ims_task.failed and result.status == "ran":
                result.status = "gap"
                result.detail = "; ".join(ims_task.problems) or "IMS DL/I emulation gap"
        if result.status == "ran":
            self._commit_step(ctx, result)
        else:
            self._rollback_step(ctx)

    def _commit_step(self, ctx: StepDbContext, result: Any) -> None:
        if ctx.use_db2 and self.db2_engine is not None:
            self.db2_engine.commit_step()
            for tbl in sorted(self.db2_engine.tables_read):
                label = f"DB2.{tbl.upper()}"
                if label not in result.reads:
                    result.reads.append(label)
            for tbl in sorted(self.db2_engine.tables_written):
                name = tbl.upper()
                label = f"DB2.{name}"
                if label not in result.writes:
                    result.writes.append(label)
                self.db2_written[name] = None
            self.db2_engine.clear_cursors()
        if ctx.ims_task is not None:
            ctx.ims_task.commit()
            for dbd in sorted(ctx.ims_task.databases_read):
                label = f"IMS.{dbd.upper()}"
                if label not in result.reads:
                    result.reads.append(label)
            for dbd in sorted(ctx.ims_task.databases_written):
                name = dbd.upper()
                label = f"IMS.{name}"
                if label not in result.writes:
                    result.writes.append(label)
                self.ims_written[name] = None

    def _rollback_step(self, ctx: StepDbContext) -> None:
        if ctx.use_db2 and self.db2_engine is not None:
            self.db2_engine.rollback_step()
            self.db2_engine.clear_cursors()
        if ctx.ims_task is not None:
            ctx.ims_task.rollback()

    # -- snapshots & carry ----------------------------------------------------

    def finish_snapshots(
        self,
        expected: Path | None,
        record: bool,
        result_factory: Callable[..., Any],
    ) -> list[Any]:
        """Record or compare `DB2.<TABLE>.json` and `IMS.<DBD>.seg` snapshots."""
        out: list[Any] = []
        if self.db2_engine is not None and self.db2_written:
            out.extend(self._finish_db2(expected, record, result_factory))
        if self.ims_databases and self.ims_written:
            out.extend(self._finish_ims(expected, record, result_factory))
        return out

    def _finish_db2(
        self, expected: Path | None, record: bool, result_factory: Callable[..., Any]
    ) -> list[Any]:
        assert self.db2_engine is not None
        tables = list(self.db2_written)
        snaps = self.db2_engine.snapshot_tables(tables)
        results: list[Any] = []
        for table in tables:
            name = db2_snapshot_name(table)
            rows = snaps.get(table, [])
            if expected is None:
                results.append(result_factory(name, "new", records=len(rows)))
                continue
            golden = expected / name
            if record:
                expected.mkdir(parents=True, exist_ok=True)
                golden.write_text(
                    json.dumps(rows, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                    newline="\n",
                )
                results.append(result_factory(name, "recorded", records=len(rows)))
                continue
            if not golden.is_file():
                results.append(
                    result_factory(
                        name,
                        "missing",
                        detail=f"no expected file {name} (run with --record)",
                        records=len(rows),
                    )
                )
                continue
            diff = _compare_db2_golden(table, rows, golden)
            results.append(
                result_factory(
                    name,
                    "same" if diff is None else "differs",
                    detail=diff,
                    records=len(rows),
                )
            )
        return results

    def _finish_ims(
        self, expected: Path | None, record: bool, result_factory: Callable[..., Any]
    ) -> list[Any]:
        results: list[Any] = []
        for dbd in self.ims_written:
            db = self.ims_databases.get(dbd)
            if db is None:
                continue
            name = ims_snapshot_name(dbd)
            payload = dump_segments_bytes(db)
            count = len(db.all_segments())
            if expected is None:
                results.append(result_factory(name, "new", records=count))
                continue
            golden = expected / name
            if record:
                expected.mkdir(parents=True, exist_ok=True)
                golden.write_bytes(payload)
                results.append(result_factory(name, "recorded", records=count))
                continue
            if not golden.is_file():
                results.append(
                    result_factory(
                        name,
                        "missing",
                        detail=f"no expected file {name} (run with --record)",
                        records=count,
                    )
                )
                continue
            diff = diff_segment_dumps(payload, golden.read_bytes(), dbd_name=dbd)
            results.append(
                result_factory(
                    name,
                    "same" if diff is None else "differs",
                    detail=diff,
                    records=count,
                )
            )
        return results

    def carry(self, folder: Path) -> None:
        """Persist DB2 SQLite and IMS segment dumps into *folder* for the next job."""
        folder.mkdir(parents=True, exist_ok=True)
        if self.db2_engine is not None and self.db2_path is not None:
            self.db2_engine.commit()
            target = folder / CARRY_DB2_FILE
            src = sqlite3.connect(str(self.db2_path))
            dest = sqlite3.connect(str(target))
            try:
                src.backup(dest)
            finally:
                dest.close()
                src.close()
        if self.ims_databases:
            ims_dir = folder / CARRY_IMS_DIR
            ims_dir.mkdir(parents=True, exist_ok=True)
            for dbd_name, db in sorted(self.ims_databases.items()):
                (ims_dir / f"{dbd_name}.seg").write_bytes(dump_segments_bytes(db))


def _compare_db2_golden(
    table: str, actual_rows: list[dict[str, Any]], golden: Path
) -> str | None:
    try:
        expected_rows = json.loads(golden.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return f"cannot read expected {golden.name}: {exc}"
    if not isinstance(expected_rows, list):
        return f"expected {golden.name} must be a JSON list of row objects"
    return diff_table_snapshots(actual_rows, expected_rows, table=table)


def _cut_has_sql_mock(cut_text: str) -> bool:
    for line in cut_text.split("\n"):
        if line.strip().upper().startswith("MOCK SQL "):
            return True
    return False


def is_ims_mock_header(header: str) -> bool:
    """True if *header* (after `MOCK `) targets an IMS DL/I or abend CALL."""
    upper = " ".join(header.strip().upper().split())
    if not upper.startswith("CALL "):
        return False
    rest = upper[5:].strip().strip("\"'")
    return rest in IMS_CALL_TARGETS


def is_sql_mock_header(header: str) -> bool:
    """True if *header* (after `MOCK `) is an `SQL ...` mock."""
    return header.strip().upper().startswith("SQL ")
