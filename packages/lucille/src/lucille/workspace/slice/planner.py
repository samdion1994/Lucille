"""Strangler-Fig extraction readiness scoring, OpenAPI 3.1, and mock plans."""

from __future__ import annotations

import logging
import os
import re
import shlex
import subprocess
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from lucille.core import workdir
from lucille.scan import api as scan_api
from lucille.workspace.floorplan import mocks as floorplan_mocks
from lucille.workspace.floorplan import source, source_extra
from lucille.workspace.floorplan.agents import lucille_command
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.scan_data import ScanDataError, load_scan

logger = logging.getLogger(__name__)

#: Supported vertical-slice grouping strategies.
GROUP_BY_MODES: tuple[str, ...] = ("domain", "transaction", "batch")

_GENERIC_PART_IDS = frozenset(
    {
        "programs",
        "batch",
        "online",
        "scripts",
        "copybooks",
        "db2_databases",
        "ims_databases",
        "other",
    }
)
_EXCLUDED_DOMAIN_ROOTS = frozenset({"copybooks", "db2_databases", "ims_databases"})
_WRITE_LETTERS = frozenset({"C", "U", "D"})
_SQL_WRITE_OPS = frozenset({"INSERT", "UPDATE", "DELETE", "MERGE"})
_FILE_WRITE_OPS = frozenset({"WRITE", "REWRITE", "DELETE"})

_PIC_REPEAT_RE = re.compile(r"([A-Za-z9$*+\-/,.])\((\d+)\)")
_OCCURS_RANGE_RE = re.compile(r"^(\d+)(?:\s+TO\s+(\d+))?", re.IGNORECASE)
_PROC_DIV_RE = re.compile(r"^\s*PROCEDURE\s+DIVISION\b", re.IGNORECASE)
_PROC_USING_RE = re.compile(r"(?<![A-Z0-9-])USING\b(.*)$", re.IGNORECASE)
_COBOL_IDENT_RE = re.compile(r"(?<![A-Z0-9-])([A-Z][A-Z0-9-]*)(?![A-Z0-9-])", re.I)
_USING_SKIP_KW = frozenset(
    {"BY", "REFERENCE", "VALUE", "CONTENT", "OPTIONAL", "RETURNING", "ADDRESS", "OF"}
)
_VAL_TOKEN_RE = re.compile(r"'([^']*)'|\"([^\"]*)\"|([+-]?\d+(?:\.\d+)?)|([A-Z0-9-]+)")
_SQL_LEN_RE = re.compile(r"\((\d+)(?:,\s*(\d+))?\)")
_SLUG_RE = re.compile(r"[^a-z0-9_-]+")
_SCAFFOLD_TIMEOUT_S = 120


class SliceError(Exception):
    """Raised when slice planning cannot proceed (missing repo, bad target)."""


@dataclass
class _Candidate:
    slice_id: str
    name: str
    label: str
    kind: str
    summary: str
    entry_points: list[str]
    files: set[str]
    exclusive_copybooks: list[str] = field(default_factory=list)
    shared_copybooks: list[str] = field(default_factory=list)


@dataclass
class _GraphContext:
    repo: Path
    graph: dict[str, Any]
    files_by_path: dict[str, dict[str, Any]]
    call_out: dict[str, set[str]]
    call_in: dict[str, set[str]]
    call_edges: list[tuple[str, str, list[str]]]
    import_out: dict[str, set[str]]
    stores: dict[tuple[str, str], dict[str, Any]]
    analyses: dict[str, dict[str, Any]]
    suites_by_program: dict[str, list[str]]


# ---------------------------------------------------------------------------
# Workspace graph loading & indexing
# ---------------------------------------------------------------------------


def _slug(value: str) -> str:
    cleaned = _SLUG_RE.sub("-", value.strip().lower()).strip("-")
    return cleaned or "slice"


def _existing_checkout_db(repo: Path) -> Path | None:
    db = workdir.default_db(repo, migrate=False)
    if db.is_symlink() or not db.is_file():
        return None
    try:
        con = scan_api.connect_database(db, readonly=True)
        try:
            row = con.execute(
                "SELECT repo_root FROM scans ORDER BY id DESC LIMIT 1"
            ).fetchone()
        finally:
            con.close()
    except scan_api.DB_ERRORS:
        logger.debug("ignoring unreadable checkout DB %s", db, exc_info=True)
        return None
    if row and row[0] and Path(str(row[0])).resolve() != repo.resolve():
        return None
    return db


def load_workspace_graph(repo: Path, *, db: Path | str | None = None) -> dict[str, Any]:
    """Scan *repo* (or read *db*) and build the floorplan graph."""
    if not repo.is_dir():
        raise SliceError(f"repository directory not found: {repo}")
    if db is not None:
        try:
            scan = load_scan(db)
        except ScanDataError as exc:
            raise SliceError(str(exc)) from exc
        return build_graph(scan, root=repo)
    existing = _existing_checkout_db(repo)
    if existing is not None:
        try:
            scan = load_scan(existing)
            return build_graph(scan, root=repo)
        except ScanDataError:
            logger.debug("falling back to fresh scan for %s", repo, exc_info=True)
    with tempfile.TemporaryDirectory(prefix="lucille-slice-") as tmpdir:
        tmp_db = Path(tmpdir) / "scan.db"
        scan_api.scan_repository(repo, tmp_db, incremental=False)
        try:
            scan = load_scan(tmp_db)
        except ScanDataError as exc:
            raise SliceError(str(exc)) from exc
        return build_graph(scan, root=repo)


def _discover_suites_by_program(repo: Path) -> dict[str, list[str]]:
    by_prog: dict[str, list[str]] = defaultdict(list)
    for cut_path in scan_api.find_suites(repo):
        prog_key = cut_path.name.split(".", 1)[0].upper()
        try:
            rel = cut_path.relative_to(repo).as_posix()
        except ValueError:
            rel = cut_path.as_posix()
        by_prog[prog_key].append(rel)
    return dict(by_prog)


def _analyze_repo_files(
    repo: Path, files_by_path: dict[str, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    analyses: dict[str, dict[str, Any]] = {}
    for path, meta in files_by_path.items():
        lang = str(meta.get("l") or "").lower()
        if lang not in ("cobol", "jcl"):
            continue
        try:
            _rel, lines, _enc = source.read_source_lines(repo, path)
        except (source.SourceError, OSError):
            logger.debug("skipping unreadable source %s", path, exc_info=True)
            continue
        analyses[path] = source.extract_analysis(lines, lang)
    return analyses


def _canonical_store_name(name: str, kind: str) -> str:
    clean = name.strip().upper().replace('"', "")
    if kind == "dataset" and "(" in clean:
        clean = clean.split("(", 1)[0]
    return clean


def _record_store_access(
    stores: dict[tuple[str, str], dict[str, Any]],
    kind: str,
    raw_name: str,
    path: str,
    *,
    writes: bool,
    reads: bool,
) -> None:
    canon = _canonical_store_name(raw_name, kind)
    if not canon or canon.startswith("&"):
        return
    key = (kind, canon)
    entry = stores.setdefault(
        key,
        {"kind": kind, "name": canon, "writers": set(), "readers": set()},
    )
    if writes:
        entry["writers"].add(path)
    if reads:
        entry["readers"].add(path)


def _index_crud_stores(
    graph: dict[str, Any], stores: dict[tuple[str, str], dict[str, Any]]
) -> None:
    crud = graph.get("crud") or {}
    members = crud.get("members") or []
    crud_stores = crud.get("stores") or []
    for cell in crud.get("cells") or []:
        if len(cell) < 3:
            continue
        m_idx, s_idx, letters = int(cell[0]), int(cell[1]), str(cell[2]).upper()
        if m_idx >= len(members) or s_idx >= len(crud_stores) or not letters:
            continue
        ref = str(members[m_idx].get("ref") or "")
        if not ref.startswith("f:"):
            continue
        st = crud_stores[s_idx]
        raw_name = str(st.get("gdg_base") or st.get("name") or "")
        kind = str(st.get("kind") or "dataset").lower()
        _record_store_access(
            stores,
            kind,
            raw_name,
            ref[2:],
            writes=any(ch in _WRITE_LETTERS for ch in letters),
            reads="R" in letters,
        )


def _index_dataset_and_code_stores(
    graph: dict[str, Any],
    analyses: dict[str, dict[str, Any]],
    stores: dict[tuple[str, str], dict[str, Any]],
) -> None:
    for ds in graph.get("datasets") or []:
        ds_name = str(ds.get("name") or "")
        for writer in ds.get("writers") or []:
            _record_store_access(
                stores, "dataset", ds_name, str(writer), writes=True, reads=False
            )
        for reader in ds.get("readers") or []:
            _record_store_access(
                stores, "dataset", ds_name, str(reader), writes=False, reads=True
            )
    for path, facts in (graph.get("code") or {}).items():
        for row in facts.get("data") or []:
            if len(row) < 3:
                continue
            name, kind, access = str(row[0]), str(row[1]).lower(), str(row[2]).lower()
            _record_store_access(
                stores,
                kind,
                name,
                path,
                writes="write" in access,
                reads="read" in access or access == "use",
            )
    for path, analysis in analyses.items():
        for sql_op in analysis.get("sqlOps") or []:
            op = str(sql_op.get("op") or "").upper()
            _record_store_access(
                stores,
                "table",
                str(sql_op.get("table") or ""),
                path,
                writes=op in _SQL_WRITE_OPS,
                reads=op == "SELECT",
            )


def _build_context(repo: Path, graph: dict[str, Any]) -> _GraphContext:
    files_by_path: dict[str, dict[str, Any]] = {
        str(f["p"]): f for f in graph.get("files") or [] if isinstance(f.get("p"), str)
    }
    call_out: dict[str, set[str]] = defaultdict(set)
    call_in: dict[str, set[str]] = defaultdict(set)
    call_edges: list[tuple[str, str, list[str]]] = []
    import_out: dict[str, set[str]] = defaultdict(set)
    for row in graph.get("links") or []:
        a, b = str(row.get("a") or ""), str(row.get("b") or "")
        if not (a.startswith("f:") and b.startswith("f:")):
            continue
        src, dst = a[2:], b[2:]
        kind = str(row.get("k") or "")
        if kind == "call":
            call_out[src].add(dst)
            call_in[dst].add(src)
            call_edges.append((src, dst, [str(n) for n in row.get("names") or []]))
        elif kind == "import":
            import_out[src].add(dst)
    analyses = _analyze_repo_files(repo, files_by_path)
    stores: dict[tuple[str, str], dict[str, Any]] = {}
    _index_crud_stores(graph, stores)
    _index_dataset_and_code_stores(graph, analyses, stores)
    return _GraphContext(
        repo=repo,
        graph=graph,
        files_by_path=files_by_path,
        call_out=call_out,
        call_in=call_in,
        call_edges=call_edges,
        import_out=import_out,
        stores=stores,
        analyses=analyses,
        suites_by_program=_discover_suites_by_program(repo),
    )


# ---------------------------------------------------------------------------
# Candidate vertical slice formation
# ---------------------------------------------------------------------------


def _call_closure(starts: set[str], call_out: dict[str, set[str]]) -> set[str]:
    seen = set(starts)
    stack = list(starts)
    while stack:
        cur = stack.pop()
        for nxt in call_out.get(cur, ()):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return seen


def _transitive_imports(files: set[str], import_out: dict[str, set[str]]) -> set[str]:
    seen: set[str] = set()
    stack = list(files)
    while stack:
        cur = stack.pop()
        for imp in import_out.get(cur, ()):
            if imp not in seen and imp not in files:
                seen.add(imp)
                stack.append(imp)
    return seen


def _attach_copybooks(candidates: list[_Candidate], ctx: _GraphContext) -> None:
    copybook_paths = {
        p for p, f in ctx.files_by_path.items() if str(f.get("kind")) == "copybook"
    }
    imported_by_slice: dict[str, set[str]] = defaultdict(set)
    per_cand: dict[str, set[str]] = {}
    for cand in candidates:
        imports = _transitive_imports(cand.files, ctx.import_out) & copybook_paths
        per_cand[cand.slice_id] = imports
        for cpy in imports:
            imported_by_slice[cpy].add(cand.slice_id)
    for cand in candidates:
        outside_importers: set[str] = set()
        for p, imps in ctx.import_out.items():
            if p not in cand.files:
                outside_importers.update(imps & copybook_paths)
        exclusive: list[str] = []
        shared: list[str] = []
        for cpy in sorted(per_cand[cand.slice_id]):
            used_elsewhere = len(imported_by_slice[cpy]) > 1 or cpy in outside_importers
            if used_elsewhere:
                shared.append(cpy)
            else:
                exclusive.append(cpy)
                cand.files.add(cpy)
        cand.exclusive_copybooks = exclusive
        cand.shared_copybooks = shared


def _node_root_part(node_id: str, parents: dict[str, str | None]) -> str:
    cur = node_id
    visited: set[str] = set()
    while parents.get(cur) and cur not in visited:
        visited.add(cur)
        cur = str(parents[cur])
    return cur


def _split_generic_by_dir(
    node_id: str, paths: list[str], ctx: _GraphContext
) -> list[_Candidate]:
    by_dir: dict[str, list[str]] = defaultdict(list)
    for p in paths:
        parts = PurePosixPath(p).parts
        key = parts[0] if len(parts) > 1 else "."
        by_dir[key].append(p)
    if len(by_dir) < 2:
        return [
            _Candidate(
                slice_id=node_id,
                name=node_id,
                label=node_id.replace("_", " ").title(),
                kind="domain",
                summary=f"Domain slice from node {node_id}.",
                entry_points=_guess_entry_points(set(paths), ctx),
                files=set(paths),
            )
        ]
    out: list[_Candidate] = []
    for folder in sorted(by_dir):
        members = set(by_dir[folder])
        label = folder if folder != "." else "Root"
        out.append(
            _Candidate(
                slice_id=f"domain.{_slug(label)}",
                name=label,
                label=label.replace("_", " ").replace("-", " ").title(),
                kind="domain",
                summary=f"Domain slice for directory '{label}'.",
                entry_points=_guess_entry_points(members, ctx),
                files=members,
            )
        )
    return out


def _guess_entry_points(files: set[str], ctx: _GraphContext) -> list[str]:
    entries = [
        p
        for p in sorted(files)
        if str(ctx.files_by_path.get(p, {}).get("kind")) in ("program", "job")
        and not (ctx.call_in.get(p, set()) & files)
    ]
    if entries:
        return entries
    return [
        p
        for p in sorted(files)
        if str(ctx.files_by_path.get(p, {}).get("kind")) in ("program", "job")
    ] or sorted(files)[:1]


def _domain_candidates(ctx: _GraphContext) -> list[_Candidate]:
    nodes = {
        str(n["id"]): n
        for n in ctx.graph.get("nodes") or []
        if isinstance(n.get("id"), str) and n.get("kind") != "external"
    }
    parents = {nid: n.get("parent") for nid, n in nodes.items()}
    non_exec_kinds = frozenset(
        {"copybook", "ddl", "dbd", "psb", "bms", "csd", "imsgen", "mfs"}
    )
    grouped: dict[str, list[str]] = defaultdict(list)
    for path, meta in ctx.files_by_path.items():
        if str(meta.get("kind")) in non_exec_kinds:
            continue
        owner = str(meta.get("n") or "")
        root = _node_root_part(owner, parents) if owner in nodes else owner
        if root in _EXCLUDED_DOMAIN_ROOTS:
            continue
        grouped[owner or "other"].append(path)
    candidates: list[_Candidate] = []
    for owner, paths in sorted(grouped.items()):
        if owner in _GENERIC_PART_IDS:
            candidates.extend(_split_generic_by_dir(owner, paths, ctx))
            continue
        node = nodes.get(owner, {})
        label = str(node.get("label") or owner)
        candidates.append(
            _Candidate(
                slice_id=owner,
                name=label,
                label=label,
                kind="domain",
                summary=str(node.get("summary") or f"Domain slice {label}."),
                entry_points=_guess_entry_points(set(paths), ctx),
                files=set(paths),
            )
        )
    for cand in candidates:
        bms = {
            imp
            for imp in _transitive_imports(cand.files, ctx.import_out)
            if str(ctx.files_by_path.get(imp, {}).get("kind")) == "bms"
        }
        cand.files |= bms
    _attach_copybooks(candidates, ctx)
    return candidates


def _transaction_candidates(ctx: _GraphContext) -> list[_Candidate]:
    by_tran: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for route in ctx.graph.get("routes") or []:
        tran = str(route.get("p") or "").strip().upper()
        if tran:
            by_tran[tran].append(route)
    candidates: list[_Candidate] = []
    for tran in sorted(by_tran):
        routes = by_tran[tran]
        entries = sorted(
            {
                str(r["f"])
                for r in routes
                if isinstance(r.get("f"), str) and str(r["f"]) in ctx.files_by_path
            }
        )
        files = _call_closure(set(entries), ctx.call_out)
        bms = {
            imp
            for imp in _transitive_imports(files, ctx.import_out)
            if str(ctx.files_by_path.get(imp, {}).get("kind")) == "bms"
        }
        files |= bms
        first = routes[0]
        candidates.append(
            _Candidate(
                slice_id=f"tran.{_slug(tran)}",
                name=tran,
                label=str(first.get("name") or f"Transaction {tran}"),
                kind="transaction",
                summary=str(first.get("d") or f"CICS/IMS transaction {tran}."),
                entry_points=entries,
                files=files,
            )
        )
    _attach_copybooks(candidates, ctx)
    return candidates


def _batch_flow_files(flow: dict[str, Any], ctx: _GraphContext) -> list[str]:
    found: list[str] = []
    for step in flow.get("steps") or []:
        ref = str(step.get("ref") or "")
        if ref.startswith("f:") and ref[2:] in ctx.files_by_path:
            found.append(ref[2:])
    about = str(flow.get("about") or "")
    if about and about in ctx.files_by_path and about not in found:
        found.insert(0, about)
    return found


def _batch_candidates(ctx: _GraphContext) -> list[_Candidate]:
    raw_flows = list(ctx.graph.get("flows") or []) + list(
        ctx.graph.get("more_flows") or []
    )
    prefixes = ("sched.", "chain.", "job.", "all.job.")
    candidates: list[_Candidate] = []
    seen_sets: set[frozenset[str]] = set()
    covered_jobs: set[str] = set()
    for flow in raw_flows:
        fid = str(flow.get("id") or "")
        if not fid.startswith(prefixes):
            continue
        step_files = _batch_flow_files(flow, ctx)
        if not step_files:
            continue
        key = frozenset(step_files)
        if key in seen_sets:
            continue
        seen_sets.add(key)
        closure = _call_closure(set(step_files), ctx.call_out)
        jobs_in = [
            p
            for p in step_files
            if str(ctx.files_by_path.get(p, {}).get("kind")) == "job"
        ]
        covered_jobs.update(jobs_in)
        short_id = fid.removeprefix("all.")
        title = str(flow.get("title") or short_id)
        candidates.append(
            _Candidate(
                slice_id=short_id,
                name=PurePosixPath(jobs_in[0]).stem.upper() if jobs_in else title,
                label=title,
                kind="batch",
                summary=str(flow.get("description") or f"Batch flow {title}."),
                entry_points=jobs_in or step_files[:1],
                files=closure,
            )
        )
    for path, meta in sorted(ctx.files_by_path.items()):
        if str(meta.get("kind")) == "job" and path not in covered_jobs:
            name = str(meta.get("name") or PurePosixPath(path).stem.upper())
            closure = _call_closure({path}, ctx.call_out)
            candidates.append(
                _Candidate(
                    slice_id=f"job.{_slug(name)}",
                    name=name,
                    label=f"Job {name}",
                    kind="batch",
                    summary=str(meta.get("d") or f"Batch job {name}."),
                    entry_points=[path],
                    files=closure,
                )
            )
    _attach_copybooks(candidates, ctx)
    return candidates


# ---------------------------------------------------------------------------
# Readiness scoring
# ---------------------------------------------------------------------------


def _slice_complexity(programs: list[str], ctx: _GraphContext) -> tuple[float, int]:
    values: list[int] = []
    code_map = ctx.graph.get("code") or {}
    for prog in programs:
        comp = (code_map.get(prog) or {}).get("complexity")
        if isinstance(comp, dict) and (comp.get("max") or comp.get("total")):
            values.append(int(comp.get("max") or comp.get("total") or 0))
            continue
        paras = (ctx.analyses.get(prog) or {}).get("paragraphs") or []
        if paras:
            values.append(max(int(p.get("complexity") or 1) for p in paras))
    if not values:
        return 0.0, 0
    return round(sum(values) / len(values), 1), max(values)


def _slice_mock_coverage(
    programs: list[str], ctx: _GraphContext
) -> tuple[float, list[str]]:
    if not programs:
        return 0.0, []
    code_map = ctx.graph.get("code") or {}
    covered: list[str] = []
    for prog in programs:
        meta = ctx.files_by_path.get(prog) or {}
        names = {
            str(meta.get("name") or "").upper(),
            PurePosixPath(prog).stem.upper(),
        }
        has_suite = any(nm in ctx.suites_by_program for nm in names if nm)
        tests_state = (code_map.get(prog) or {}).get("metrics", {}).get("tests")
        if has_suite or (tests_state and str(tests_state).lower() != "none"):
            covered.append(prog)
    pct = round((len(covered) / len(programs)) * 100.0, 1)
    return pct, covered


def _slice_shared_mutable_stores(
    slice_files: set[str], ctx: _GraphContext
) -> list[dict[str, Any]]:
    shared: list[dict[str, Any]] = []
    for (_kind, _name), info in sorted(ctx.stores.items()):
        writers: set[str] = info["writers"]
        readers: set[str] = info["readers"]
        in_writers = sorted(writers & slice_files)
        out_writers = sorted(writers - slice_files)
        out_readers = sorted(readers - slice_files)
        if in_writers and (out_writers or out_readers):
            shared.append(
                {
                    "name": info["name"],
                    "kind": info["kind"],
                    "writersInside": in_writers,
                    "writersOutside": out_writers,
                    "readersOutside": out_readers,
                }
            )
    return shared


def _slice_dynamics(slice_files: set[str], ctx: _GraphContext) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for path in sorted(slice_files):
        for dyn in (ctx.analyses.get(path) or {}).get("dynamics") or []:
            found.append(
                {
                    "path": path,
                    "kind": str(dyn.get("kind") or ""),
                    "target": str(dyn.get("target") or ""),
                    "line": int(dyn.get("line") or 0),
                    "detail": str(dyn.get("detail") or ""),
                }
            )
    return found


def _compute_deductions(
    ext_callers: int,
    ext_callees: int,
    shared_stores: int,
    dynamics: int,
    max_cc: int,
    mock_pct: float,
    program_count: int,
) -> tuple[int, str, list[dict[str, Any]]]:
    deductions: list[dict[str, Any]] = []
    if shared_stores:
        pts = min(45, shared_stores * 20)
        deductions.append(
            {
                "factor": "sharedMutableStores",
                "count": shared_stores,
                "points": pts,
                "reason": "Datasets/tables written inside slice and accessed outside",
            }
        )
    if ext_callers:
        pts = min(20, ext_callers * 6)
        deductions.append(
            {
                "factor": "externalCallers",
                "count": ext_callers,
                "points": pts,
                "reason": "Inbound calls from outside the slice require a facade",
            }
        )
    if ext_callees:
        pts = min(15, ext_callees * 5)
        deductions.append(
            {
                "factor": "externalCallees",
                "count": ext_callees,
                "points": pts,
                "reason": "Outbound calls outside the slice require stubs or anti-corruption proxies",
            }
        )
    if dynamics:
        pts = min(25, dynamics * 7)
        deductions.append(
            {
                "factor": "dynamicBoundaries",
                "count": dynamics,
                "points": pts,
                "reason": "Dynamic CALL/CICS/MQ/SQL/JCL boundaries reduce static predictability",
            }
        )
    if max_cc > 10:
        pts = min(15, max_cc - 10)
        deductions.append(
            {
                "factor": "complexity",
                "count": max_cc,
                "points": pts,
                "reason": f"Max cyclomatic complexity ({max_cc}) exceeds threshold (10)",
            }
        )
    if program_count > 0 and mock_pct < 100.0:
        pts = round(((100.0 - mock_pct) / 100.0) * 10)
        if pts > 0:
            deductions.append(
                {
                    "factor": "mockCoverage",
                    "count": round(100.0 - mock_pct, 1),
                    "points": pts,
                    "reason": f"Characterization mock coverage is {mock_pct:.1f}%",
                }
            )
    score = max(0, min(100, 100 - sum(int(d["points"]) for d in deductions)))
    tier = "ready" if score >= 75 else ("moderate" if score >= 45 else "coupled")
    return score, tier, deductions


def _score_candidate(cand: _Candidate, ctx: _GraphContext) -> dict[str, Any]:
    programs = sorted(
        p
        for p in cand.files
        if str(ctx.files_by_path.get(p, {}).get("kind")) == "program"
    )
    ext_callers = [
        {"from": src, "to": dst, "names": names}
        for src, dst, names in ctx.call_edges
        if src not in cand.files and dst in cand.files
    ]
    ext_callees = [
        {"from": src, "to": dst, "names": names}
        for src, dst, names in ctx.call_edges
        if src in cand.files and dst not in cand.files
    ]
    shared_stores = _slice_shared_mutable_stores(cand.files, ctx)
    dynamics = _slice_dynamics(cand.files, ctx)
    avg_cc, max_cc = _slice_complexity(programs, ctx)
    mock_pct, covered_progs = _slice_mock_coverage(programs, ctx)
    score, tier, deductions = _compute_deductions(
        len(ext_callers),
        len(ext_callees),
        len(shared_stores),
        len(dynamics),
        max_cc,
        mock_pct,
        len(programs),
    )
    return {
        "id": cand.slice_id,
        "name": cand.name,
        "label": cand.label,
        "kind": cand.kind,
        "summary": cand.summary,
        "readinessScore": score,
        "tier": tier,
        "entryPoints": cand.entry_points,
        "programs": programs,
        "files": sorted(cand.files),
        "exclusiveCopybooks": cand.exclusive_copybooks,
        "sharedCopybooks": cand.shared_copybooks,
        "metrics": {
            "programCount": len(programs),
            "fileCount": len(cand.files),
            "externalCallersCount": len(ext_callers),
            "externalCalleesCount": len(ext_callees),
            "sharedMutableStoreCount": len(shared_stores),
            "dynamicBoundaryCount": len(dynamics),
            "avgComplexity": avg_cc,
            "maxComplexity": max_cc,
            "mockCoveragePct": mock_pct,
            "mockedPrograms": covered_progs,
        },
        "externalCallers": ext_callers,
        "externalCallees": ext_callees,
        "sharedMutableStores": shared_stores,
        "dynamicBoundaries": dynamics,
        "deductions": deductions,
    }


# ---------------------------------------------------------------------------
# COBOL PIC -> JSON Schema & OpenAPI 3.1 generator
# ---------------------------------------------------------------------------


def _expand_pic(pic: str) -> str:
    return _PIC_REPEAT_RE.sub(lambda m: m.group(1) * int(m.group(2)), pic.upper())


def _parse_88_values(
    conditions: list[dict[str, Any]], *, numeric_kind: str
) -> tuple[list[Any], dict[str, Any]]:
    enum_vals: list[Any] = []
    cond_map: dict[str, Any] = {}
    for cond in conditions:
        cname = str(cond.get("name") or "").upper()
        raw = str(cond.get("value") or "").strip()
        if not raw:
            continue
        parsed: list[Any] = []
        for match in _VAL_TOKEN_RE.finditer(raw):
            q1, q2, num, bare = match.groups()
            tok = q1 if q1 is not None else (q2 if q2 is not None else num or bare)
            if not tok or tok.upper() in ("THRU", "THROUGH", "ALL", "VALUES", "VALUE"):
                continue
            val = _coerce_enum_value(tok, numeric_kind)
            parsed.append(val)
            if val not in enum_vals:
                enum_vals.append(val)
        if cname and parsed:
            cond_map[cname] = parsed[0] if len(parsed) == 1 else parsed
    return enum_vals, cond_map


def _coerce_enum_value(tok: str, numeric_kind: str) -> Any:
    if numeric_kind == "integer":
        try:
            return int(tok)
        except ValueError:
            return tok
    if numeric_kind == "number":
        try:
            return float(tok)
        except ValueError:
            return tok
    return tok


def _wrap_occurs(schema: dict[str, Any], occurs: str) -> dict[str, Any]:
    if not occurs:
        return schema
    match = _OCCURS_RANGE_RE.match(occurs.strip())
    if not match:
        return {"type": "array", "items": schema}
    first = int(match.group(1))
    second = int(match.group(2)) if match.group(2) else first
    out: dict[str, Any] = {"type": "array", "items": schema, "maxItems": second}
    if match.group(2):
        out["minItems"] = first
    return out


def pic_to_json_schema(
    pic: str,
    *,
    conditions: list[dict[str, Any]] | None = None,
    occurs: str = "",
) -> dict[str, Any]:
    """Map a COBOL ``PIC`` clause (and optional ``88``-levels / ``OCCURS``) to JSON Schema."""
    norm = pic.strip().upper()
    if not norm:
        return _wrap_occurs({"type": "string"}, occurs)
    expanded = _expand_pic(norm)
    has_alpha = any(ch in expanded for ch in ("X", "A"))
    has_decimal = "V" in expanded or "." in expanded
    has_digits = any(ch in expanded for ch in ("9", "Z"))
    signed = expanded.startswith("S") or any(ch in expanded for ch in ("+", "-"))
    if has_alpha:
        length = sum(1 for ch in expanded if ch in "XA9B0/")
        schema: dict[str, Any] = {
            "type": "string",
            "maxLength": max(1, length),
            "x-cobol-pic": norm,
        }
        num_kind = "string"
    elif has_digits and has_decimal:
        sep = "V" if "V" in expanded else "."
        left, right = expanded.split(sep, 1)
        int_digits = sum(1 for ch in left if ch in "9Z")
        frac_digits = sum(1 for ch in right if ch in "9Z")
        schema = {
            "type": "number",
            "x-cobol-pic": norm,
            "x-cobol-precision": int_digits + frac_digits,
            "x-cobol-scale": frac_digits,
        }
        if not signed:
            schema["minimum"] = 0
        num_kind = "number"
    elif has_digits:
        digits = sum(1 for ch in expanded if ch in "9Z")
        schema = {"type": "integer", "x-cobol-pic": norm}
        if 0 < digits <= 18:
            limit = (10**digits) - 1
            schema["minimum"] = -limit if signed else 0
            schema["maximum"] = limit
        num_kind = "integer"
    else:
        schema = {"type": "string", "x-cobol-pic": norm}
        num_kind = "string"
    if conditions:
        enum_vals, cond_map = _parse_88_values(conditions, numeric_kind=num_kind)
        if enum_vals:
            schema["enum"] = enum_vals
        if cond_map:
            schema["x-cobol-conditions"] = cond_map
    return _wrap_occurs(schema, occurs)


def _extract_proc_using_params(lines: list[str]) -> list[str]:
    in_header = False
    buf: list[str] = []
    for _lineno, code in source.cobol_code_lines(lines):
        if not in_header:
            if _PROC_DIV_RE.match(code):
                in_header = True
                buf.append(code)
                if "." in code:
                    break
        else:
            buf.append(code)
            if "." in code:
                break
    joined = " ".join(buf)
    match = _PROC_USING_RE.search(joined)
    if not match:
        return []
    tail = match.group(1).split(".", 1)[0]
    params: list[str] = []
    for tok_m in _COBOL_IDENT_RE.finditer(tail):
        tok = tok_m.group(1).upper()
        if tok not in _USING_SKIP_KW and tok not in params:
            params.append(tok)
    return params


def _build_record_schema(
    root_name: str,
    symbols: dict[str, dict[str, Any]],
    children_by_parent: dict[str, list[dict[str, Any]]],
    visiting: set[str] | None = None,
) -> dict[str, Any]:
    seen = set(visiting or ())
    if root_name in seen:
        return {"type": "object"}
    seen.add(root_name)
    sym = symbols.get(root_name)
    if sym is None:
        return {"type": "object"}
    pic = str(sym.get("pic") or "")
    kids = [
        c for c in children_by_parent.get(root_name, []) if str(c.get("level")) != "88"
    ]
    if pic and not kids:
        return pic_to_json_schema(
            pic,
            conditions=list(sym.get("conditions") or []),
            occurs=str(sym.get("occurs") or ""),
        )
    props: dict[str, Any] = {}
    for child in kids:
        cname = str(child.get("name") or "")
        if cname:
            props[cname] = _build_record_schema(
                cname, symbols, children_by_parent, seen
            )
    obj: dict[str, Any] = {"type": "object", "properties": props}
    if sym.get("section"):
        obj["x-cobol-section"] = str(sym["section"])
    if sym.get("path"):
        obj["x-cobol-source"] = str(sym["path"])
    return _wrap_occurs(obj, str(sym.get("occurs") or ""))


def _select_entry_records(
    using_params: list[str], symbols: dict[str, dict[str, Any]]
) -> list[str]:
    chosen: list[str] = []
    for name in using_params:
        if name in symbols and name not in chosen:
            chosen.append(name)
    for name, sym in symbols.items():
        if (
            str(sym.get("section") or "").upper() == "LINKAGE"
            and str(sym.get("level")) in ("01", "77")
            and name not in chosen
        ):
            chosen.append(name)
    if chosen:
        return chosen
    for name, sym in symbols.items():
        if str(sym.get("level")) in ("01", "77") and (
            sym.get("fromCopybook") or str(sym.get("section") or "").upper() == "FILE"
        ):
            chosen.append(name)
    if chosen:
        return chosen[:6]
    return [
        name for name, sym in symbols.items() if str(sym.get("level")) in ("01", "77")
    ][:4]


def _sql_col_schema(col: dict[str, Any]) -> dict[str, Any]:
    dtype = str(col.get("type") or "").upper()
    if "TIMESTAMP" in dtype:
        return {"type": "string", "format": "date-time"}
    if "DATE" in dtype:
        return {"type": "string", "format": "date"}
    if any(k in dtype for k in ("INT", "SMALLINT", "BIGINT")):
        return {"type": "integer"}
    if any(k in dtype for k in ("DEC", "NUM", "FLOAT", "DOUBLE")):
        return {"type": "number"}
    m_len = _SQL_LEN_RE.search(dtype)
    schema: dict[str, Any] = {"type": "string"}
    if m_len:
        schema["maxLength"] = int(m_len.group(1))
    return schema


def _collect_slice_resources(
    graph: dict[str, Any], slice_files: set[str], schemas: dict[str, Any]
) -> dict[str, Any]:
    tables: set[str] = set()
    datasets: set[str] = set()
    for path in slice_files:
        for row in (graph.get("code") or {}).get(path, {}).get("data") or []:
            if len(row) < 2:
                continue
            name, kind = str(row[0]).upper(), str(row[1]).lower()
            if kind in ("table", "view"):
                tables.add(name)
            elif kind == "dataset":
                datasets.add(name)
    for ds in graph.get("datasets") or []:
        users = set(ds.get("writers") or []) | set(ds.get("readers") or [])
        if users & slice_files:
            datasets.add(str(ds.get("name") or "").upper())
    for res in graph.get("devres") or []:
        rname = str(res.get("name") or "").upper()
        if res.get("kind") == "db2_table" and rname in tables:
            cols = (res.get("schema") or {}).get("columns") or []
            props = {str(c["n"]): _sql_col_schema(c) for c in cols if c.get("n")}
            schemas.setdefault(
                f"Table_{_slug(rname).upper()}",
                {"type": "object", "properties": props, "x-db2-table": rname},
            )
    screens = [
        {
            "name": str(s.get("name") or ""),
            "title": str(s.get("title") or ""),
            "file": str(s.get("file") or ""),
        }
        for s in graph.get("screens") or []
        if str(s.get("program") or "") in slice_files
        or str(s.get("file") or "") in slice_files
    ]
    return {
        "db2Tables": sorted(tables),
        "datasets": sorted(d for d in datasets if d),
        "screens": screens,
    }


def _program_contract_schemas(
    repo: Path,
    graph: dict[str, Any],
    prog_path: str,
    schemas: dict[str, Any],
) -> list[str]:
    try:
        sym_payload = source_extra.read_source_symbols(repo, graph, prog_path)
        _rel, lines, _enc = source.read_source_lines(repo, prog_path)
    except (source.SourceError, OSError):
        logger.debug("skipping contract symbols for %s", prog_path, exc_info=True)
        return []
    symbols: dict[str, dict[str, Any]] = sym_payload.get("symbols") or {}
    if not symbols:
        return []
    children_by_parent: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for sym in symbols.values():
        parent = str(sym.get("parent") or "")
        if parent:
            children_by_parent[parent].append(sym)
    using_params = _extract_proc_using_params(lines)
    record_names = _select_entry_records(using_params, symbols)
    added: list[str] = []
    for rec in record_names:
        schema = _build_record_schema(rec, symbols, children_by_parent)
        schemas[rec] = schema
        added.append(rec)
    return added


def _make_operation(
    op_id: str,
    summary: str,
    tag: str,
    record_refs: list[str],
    entry_meta: dict[str, Any],
) -> dict[str, Any]:
    if len(record_refs) == 1:
        body_schema: dict[str, Any] = {"$ref": f"#/components/schemas/{record_refs[0]}"}
    elif record_refs:
        body_schema = {
            "type": "object",
            "properties": {
                r: {"$ref": f"#/components/schemas/{r}"} for r in record_refs
            },
        }
    else:
        body_schema = {"type": "object"}
    return {
        "post": {
            "operationId": op_id,
            "summary": summary,
            "tags": [tag],
            "requestBody": {
                "required": bool(record_refs),
                "content": {"application/json": {"schema": body_schema}},
            },
            "responses": {
                "200": {
                    "description": "Successful execution response",
                    "content": {"application/json": {"schema": body_schema}},
                },
                "400": {"description": "Invalid request payload"},
                "500": {"description": "Mainframe or bridge execution error"},
            },
            "x-cobol-entry": entry_meta,
        }
    }


def build_openapi_spec(
    repo: Path, graph: dict[str, Any], slice_data: dict[str, Any]
) -> dict[str, Any]:
    """Synthesize an OpenAPI 3.1.0 JSON contract for *slice_data*."""
    slice_files = set(slice_data.get("files") or [])
    schemas: dict[str, Any] = {}
    paths: dict[str, Any] = {}
    tag = str(slice_data.get("name") or slice_data.get("id") or "slice")
    files_by_path = {
        str(f["p"]): f for f in graph.get("files") or [] if isinstance(f.get("p"), str)
    }
    routes_in = [
        r for r in graph.get("routes") or [] if str(r.get("f") or "") in slice_files
    ]
    covered_progs: set[str] = set()
    for route in routes_in:
        tran = str(route.get("p") or "").upper()
        prog_path = str(route.get("f") or "")
        covered_progs.add(prog_path)
        refs = _program_contract_schemas(repo, graph, prog_path, schemas)
        paths[f"/transactions/{_slug(tran)}"] = _make_operation(
            f"invoke_{_slug(tran)}",
            str(route.get("d") or f"Invoke transaction {tran}"),
            tag,
            refs,
            {"kind": "transaction", "transaction": tran, "program": prog_path},
        )
    entries = list(slice_data.get("entryPoints") or slice_data.get("programs") or [])
    for entry in entries:
        if entry in covered_progs:
            continue
        meta = files_by_path.get(entry) or {}
        kind = str(meta.get("kind") or "program")
        name = str(meta.get("name") or PurePosixPath(entry).stem.upper())
        if kind == "job":
            refs = []
            for prog in slice_data.get("programs") or []:
                refs.extend(_program_contract_schemas(repo, graph, prog, schemas))
            paths[f"/jobs/{_slug(name)}"] = _make_operation(
                f"run_job_{_slug(name)}",
                str(meta.get("d") or f"Trigger batch job {name}"),
                tag,
                list(dict.fromkeys(refs)),
                {"kind": "job", "job": name, "path": entry},
            )
        else:
            refs = _program_contract_schemas(repo, graph, entry, schemas)
            paths[f"/programs/{_slug(name)}"] = _make_operation(
                f"call_{_slug(name)}",
                str(meta.get("d") or f"Invoke program {name}"),
                tag,
                refs,
                {"kind": "program", "program": name, "path": entry},
            )
    resources = _collect_slice_resources(graph, slice_files, schemas)
    return {
        "openapi": "3.1.0",
        "info": {
            "title": f"{slice_data.get('label') or tag} Strangler-Fig API",
            "version": "1.0.0",
            "description": str(slice_data.get("summary") or ""),
            "x-lucille-slice": {
                "id": slice_data.get("id"),
                "kind": slice_data.get("kind"),
                "readinessScore": slice_data.get("readinessScore"),
                "tier": slice_data.get("tier"),
            },
        },
        "paths": paths,
        "components": {"schemas": schemas},
        "x-mainframe-resources": resources,
    }


# ---------------------------------------------------------------------------
# Characterization test plan & optional subprocess scaffolding
# ---------------------------------------------------------------------------


def _program_boundaries(
    prog: str, graph: dict[str, Any], analysis: dict[str, Any]
) -> dict[str, list[str]]:
    calls = sorted({str(c.get("target") or "") for c in analysis.get("calls") or []})
    sql_tables = sorted(
        {str(s.get("table") or "") for s in analysis.get("sqlOps") or []}
    )
    files = sorted(
        {str(f.get("fileName") or "") for f in analysis.get("fileOps") or []}
        | {str(a.get("dd") or "") for a in analysis.get("assigns") or []}
    )
    dynamics = analysis.get("dynamics") or []
    cics_q = sorted(
        {str(d.get("target") or "") for d in dynamics if d.get("kind") == "cics_queue"}
    )
    mq = sorted({str(d.get("target") or "") for d in dynamics if d.get("kind") == "mq"})
    dyn_calls = sorted(
        {
            str(d.get("target") or "")
            for d in dynamics
            if d.get("kind") in ("dynamic_call", "dynamic_cics")
        }
    )
    code_entry = (graph.get("code") or {}).get(prog) or {}
    for row in code_entry.get("calls") or []:
        if row and str(row[0]) not in calls:
            calls.append(str(row[0]))
    return {
        "calls": sorted(c for c in calls if c),
        "sqlTables": [t for t in sql_tables if t],
        "files": [f for f in files if f],
        "cicsQueues": [q for q in cics_q if q],
        "mq": [m for m in mq if m],
        "dynamicCalls": [d for d in dyn_calls if d],
    }


def build_mock_plan(
    repo: Path,
    graph: dict[str, Any],
    slice_data: dict[str, Any],
    analyses: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a characterization test plan with ready-to-run ``lu mock`` commands."""
    files_by_path = {
        str(f["p"]): f for f in graph.get("files") or [] if isinstance(f.get("p"), str)
    }
    suites = _discover_suites_by_program(repo)
    analyzed = (
        analyses if analyses is not None else _analyze_repo_files(repo, files_by_path)
    )
    entries = set(slice_data.get("entryPoints") or [])
    cobol_progs = sorted(
        (
            p
            for p in slice_data.get("programs") or []
            if str((files_by_path.get(p) or {}).get("l") or "").lower() == "cobol"
        ),
        key=lambda p: (p not in entries, p),
    )
    plan_items: list[dict[str, Any]] = []
    for prog in cobol_progs:
        meta = files_by_path.get(prog) or {}
        name = str(meta.get("name") or PurePosixPath(prog).stem.upper())
        existing = suites.get(name.upper()) or suites.get(
            PurePosixPath(prog).stem.upper(), []
        )
        extra_dirs = floorplan_mocks.copybook_dirs(graph, prog)
        extra_flags = [
            arg for folder in extra_dirs for arg in ("--extra-copybook-path", folder)
        ]
        deps_cmd = "lu " + shlex.join(["mock", "dependencies", prog, *extra_flags])
        init_cmd = "lu " + shlex.join(["mock", "init", prog, *extra_flags])
        plan_items.append(
            {
                "program": name,
                "path": prog,
                "isEntryPoint": prog in entries,
                "hasMockSuite": bool(existing),
                "existingSuites": sorted(existing),
                "copybookDirs": extra_dirs,
                "boundaries": _program_boundaries(
                    prog, graph, analyzed.get(prog) or {}
                ),
                "commands": {
                    "dependencies": deps_cmd,
                    "init": init_cmd,
                },
            }
        )
    return {
        "sliceId": slice_data.get("id"),
        "totalPrograms": len(plan_items),
        "coveredPrograms": sum(1 for item in plan_items if item["hasMockSuite"]),
        "programs": plan_items,
    }


def scaffold_mocks(repo: Path, mock_plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Invoke ``lu mock init`` in a child process for each uncovered program.

    Uses :func:`lucille.workspace.floorplan.agents.lucille_command` (which
    delegates to :mod:`lucille.core.selfexec`) and never imports
    ``lucille.mock``.
    """
    base_cmd = lucille_command(repo)
    results: list[dict[str, Any]] = []
    for item in mock_plan.get("programs") or []:
        if item.get("hasMockSuite"):
            results.append(
                {
                    "path": item["path"],
                    "status": "skipped",
                    "reason": "already has .cut suite",
                }
            )
            continue
        extra_flags = [
            arg
            for folder in item.get("copybookDirs") or []
            for arg in ("--extra-copybook-path", str(folder))
        ]
        argv = [*base_cmd, "mock", "init", str(item["path"]), *extra_flags]
        try:
            proc = subprocess.run(
                argv,
                cwd=repo,
                env={**os.environ, "PYTHONIOENCODING": "utf-8", "NO_COLOR": "1"},
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_SCAFFOLD_TIMEOUT_S,
                check=False,
            )
            results.append(
                {
                    "path": item["path"],
                    "status": "created" if proc.returncode == 0 else "failed",
                    "returncode": proc.returncode,
                    "output": (proc.stdout or proc.stderr).strip()[:500],
                }
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.debug("mock scaffold failed for %s", item["path"], exc_info=True)
            results.append(
                {
                    "path": item["path"],
                    "status": "failed",
                    "error": str(exc),
                }
            )
    return results


# ---------------------------------------------------------------------------
# Target matching & top-level planner
# ---------------------------------------------------------------------------


def resolve_target_slice(slices: list[dict[str, Any]], target: str) -> dict[str, Any]:
    """Find the slice matching *target* (id, name, label, or member), else raise."""
    wanted = target.strip()
    wanted_low = wanted.lower()
    wanted_up = wanted.upper()
    for item in slices:
        if wanted_low in (
            str(item["id"]).lower(),
            str(item["name"]).lower(),
            str(item["label"]).lower(),
        ):
            return item
    for item in slices:
        for member in (
            list(item.get("entryPoints") or [])
            + list(item.get("programs") or [])
            + list(item.get("files") or [])
        ):
            if (
                wanted_low == member.lower()
                or wanted_up == PurePosixPath(member).stem.upper()
            ):
                return item
    available = ", ".join(str(s["id"]) for s in slices) or "(none)"
    raise SliceError(f"unknown target {target!r}; available slices: {available}")


def plan_slices(
    repo: str | Path,
    *,
    group_by: str = "domain",
    target: str | None = None,
    db: Path | str | None = None,
    graph: dict[str, Any] | None = None,
    include_openapi: bool = False,
) -> dict[str, Any]:
    """Rank vertical slices by Strangler-Fig extraction readiness."""
    if group_by not in GROUP_BY_MODES:
        raise SliceError(
            f"group_by must be one of {', '.join(GROUP_BY_MODES)}, got {group_by!r}"
        )
    repo_path = Path(repo)
    if not repo_path.is_dir():
        raise SliceError(f"repository directory not found: {repo_path}")
    ws_graph = graph if graph is not None else load_workspace_graph(repo_path, db=db)
    ctx = _build_context(repo_path, ws_graph)
    if group_by == "domain":
        candidates = _domain_candidates(ctx)
    elif group_by == "transaction":
        candidates = _transaction_candidates(ctx)
    else:
        candidates = _batch_candidates(ctx)
    scored = [_score_candidate(cand, ctx) for cand in candidates]
    scored.sort(key=lambda s: (-int(s["readinessScore"]), str(s["id"])))

    selected: dict[str, Any] | None = None
    if target is not None:
        selected = resolve_target_slice(scored, target)
    elif scored:
        selected = scored[0]

    openapi_spec: dict[str, Any] | None = None
    mock_plan: dict[str, Any] | None = None
    if selected is not None:
        mock_plan = build_mock_plan(repo_path, ws_graph, selected, ctx.analyses)
        if target is not None or include_openapi:
            openapi_spec = build_openapi_spec(repo_path, ws_graph, selected)

    return {
        "repo": str(repo_path),
        "groupBy": group_by,
        "summary": {
            "totalSlices": len(scored),
            "ready": sum(1 for s in scored if s["tier"] == "ready"),
            "moderate": sum(1 for s in scored if s["tier"] == "moderate"),
            "coupled": sum(1 for s in scored if s["tier"] == "coupled"),
            "topCandidate": scored[0]["id"] if scored else None,
        },
        "slices": scored,
        "selected": selected,
        "openapi": openapi_spec,
        "mockPlan": mock_plan,
    }
