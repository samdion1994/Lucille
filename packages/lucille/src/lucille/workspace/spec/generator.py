"""Living functional specification and decision-table generator (``lu spec``).

Synthesizes a structured specification for a COBOL program, CICS transaction,
or JCL batch job from the workspace floorplan graph, source analysis, copybook
data structures, business rules, O(N) decision-table extraction, error/side-effect
detection, and ``.cut`` mock verification suites.
"""

from __future__ import annotations

import json
import logging
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from lucille.cobol import api as cobol_api
from lucille.core import workdir
from lucille.core.lines import split_source_lines
from lucille.scan import api as scan_api
from lucille.workspace.floorplan import saved, source, source_extra
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.scan_data import ScanData, ScanDataError, load_scan

logger = logging.getLogger(__name__)

SPEC_SCHEMA = "lucille/spec@1"
DYNAMIC_BADGE = "⚡ Dynamic / Runtime"
MAX_WS_ITEMS = 60
MAX_ACTION_CHARS = 140

_COBOL_DIV_RE = re.compile(
    r"^\s*(IDENTIFICATION|ID|ENVIRONMENT|DATA|PROCEDURE)\s+DIVISION\b",
    re.IGNORECASE,
)
_COBOL_SEC_RE = re.compile(r"^\s*([A-Z0-9][A-Z0-9-]*)\s+SECTION\s*\.", re.I)
_COBOL_PARA_RE = re.compile(r"^ {0,3}([A-Z0-9][A-Z0-9-]*)\s*\.\s*(?:\*>.*)?$", re.I)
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
_EXEC_START_RE = re.compile(r"^\s*EXEC\s+(SQL|CICS)\b", re.IGNORECASE)
_END_EXEC_RE = re.compile(r"\bEND-EXEC\b", re.IGNORECASE)
_EVALUATE_RE = re.compile(r"^\s*EVALUATE\s+(.+)$", re.IGNORECASE)
_WHEN_RE = re.compile(r"^\s*WHEN\s+(.+)$", re.IGNORECASE)
_END_EVALUATE_RE = re.compile(r"^\s*END-EVALUATE\b", re.IGNORECASE)
_ELSE_IF_RE = re.compile(r"^\s*ELSE\s+IF\s+(.+)$", re.IGNORECASE)
_ELSE_RE = re.compile(r"^\s*ELSE\b(.*)$", re.IGNORECASE)
_IF_RE = re.compile(r"^\s*IF\s+(.+)$", re.IGNORECASE)
_END_IF_RE = re.compile(r"^\s*END-IF\b", re.IGNORECASE)
_COND_CONT_RE = re.compile(r"^\s*(?:AND|OR|ALSO|NOT)\b", re.IGNORECASE)
_STMT_VERB_RE = re.compile(
    r"^\s*(?:MOVE|COMPUTE|ADD|SUBTRACT|MULTIPLY|DIVIDE|SET|STRING|UNSTRING|"
    r"ACCEPT|INITIALIZE|READ|WRITE|REWRITE|DELETE|CALL|PERFORM|DISPLAY|"
    r"INSPECT|SEARCH|OPEN|CLOSE|GOBACK|STOP|EXIT|GO|CONTINUE|EXEC|NEXT|"
    r"IF|ELSE|END-IF|EVALUATE|WHEN|END-EVALUATE|END-PERFORM)\b",
    re.IGNORECASE,
)
_PERIOD_END_RE = re.compile(r"\.\s*$")
_STR_MASK_RE = re.compile(r"'[^']*'|\"[^\"]*\"")

_MOVE_ERR_RE = re.compile(
    r"(?<![A-Z0-9-])MOVE\s+"
    r"('(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|[+-]?\d+(?:\.\d+)?|[A-Z][A-Z0-9-]*)"
    r"\s+TO\s+([A-Z0-9][A-Z0-9\s,-]*)",
    re.IGNORECASE,
)
_SET_ERR_RE = re.compile(
    r"(?<![A-Z0-9-])SET\s+([A-Z][A-Z0-9-]*)\s+TO\s+TRUE\b",
    re.IGNORECASE,
)
_ERR_TARGET_RE = re.compile(
    r"(?:^RETURN-CODE$|^SQLCODE$|^EIBRESP$|"
    r"(?:^|-)(?:STATUS|STAT|ERR|ERROR|RC|RET-?CODE|RETURN-?CODE|FLAG|FLG|"
    r"REASON|MSG|MESSAGE|CD|CODE|IND)$|"
    r"(?:ERR|ERROR|REJECT|FAIL|INVALID|ABEND))",
    re.IGNORECASE,
)
_STRICT_ERR_TARGET_RE = re.compile(
    r"(?:^RETURN-CODE$|ERR|ERROR|RC$|RET-?CODE|RETURN-?CODE|REASON|REJECT|FAIL|ABEND)",
    re.IGNORECASE,
)
_ERR_LIT_RE = re.compile(
    r"^(?:E[A-Z0-9_-]*|9\d+|8|12|16|N|F|ERR.*|INVALID.*|FAIL.*|REJECT.*|BAD.*|NOT\s+FOUND.*)$",
    re.IGNORECASE,
)
_BENIGN_LITS = frozenset(
    {
        "",
        "0",
        "00",
        "000",
        "0000",
        "Y",
        "OK",
        "OKAY",
        "SPACE",
        "SPACES",
        "ZERO",
        "ZEROS",
        "ZEROES",
        "LOW-VALUE",
        "LOW-VALUES",
    }
)
_SET_ERR_NAME_RE = re.compile(
    r"(?:ERR|ERROR|INVALID|FAIL|BAD|REJECT|NOT-?FOUND|ABEND|OVERFLOW)",
    re.IGNORECASE,
)

_CUT_SUITE_RE = re.compile(
    r"^\s*(?:TESTSUITE|SUITE)\s+(?:\"([^\"]+)\"|'([^']+)'|(\S+))",
    re.IGNORECASE,
)
_CUT_PROG_RE = re.compile(
    r"^\s*(?:PROGRAM|TARGET)\s+(?:\"([^\"]+)\"|'([^']+)'|([A-Z0-9@#$_-]+))",
    re.IGNORECASE,
)
_CUT_CASE_RE = re.compile(
    r"^\s*(?:TESTCASE|TEST)\s+(?:\"([^\"]+)\"|'([^']+)'|(\S+))",
    re.IGNORECASE,
)
_CUT_REAL_CALL_RE = re.compile(
    r"^\s*USE\s+REAL\s+CALL\s+[\"']([A-Z0-9@#$_-]+)[\"']",
    re.IGNORECASE,
)
_CUT_MOCK_RE = re.compile(
    r"^\s*(?:MOCK|VERIFY)\s+(CALL|SQL|CICS|MQ|DLI|READ|WRITE|REWRITE|DELETE|OPEN|CLOSE)\s+"
    r"(?:\"([^\"]+)\"|'([^']+)'|([A-Z0-9@#$_-]+))?",
    re.IGNORECASE,
)
_CUT_EXPECT_RE = re.compile(
    r"^\s*EXPECT\s+([A-Z0-9][A-Z0-9-]*)\b",
    re.IGNORECASE,
)
_TOKEN_RE = re.compile(r"[A-Z][A-Z0-9-]{2,}", re.IGNORECASE)
_STOP_TOKENS = frozenset(
    {
        "THE",
        "AND",
        "FOR",
        "NOT",
        "WITH",
        "FROM",
        "INTO",
        "WHEN",
        "THEN",
        "ELSE",
        "CHECKS",
        "CALCULATES",
        "MOVE",
        "TRUE",
        "FALSE",
        "SPACES",
        "ZEROS",
        "ZERO",
        "EQUAL",
        "GREATER",
        "LESS",
        "THAN",
        "NUMERIC",
    }
)


class SpecError(Exception):
    """Raised when a specification target or repository cannot be resolved."""


@dataclass
class _ResolvedTarget:
    target: str
    kind: str
    primary_path: str
    program_paths: list[str]
    all_paths: list[str]
    file_entry: dict[str, Any] | None = None
    route: dict[str, Any] | None = None
    flow: dict[str, Any] | None = None
    summary: str = ""


@dataclass
class _DecisionFrame:
    kind: str
    paragraph: str
    line: int
    subject: str
    rows: list[dict[str, Any]] = field(default_factory=list)
    pending_whens: list[tuple[str, int]] = field(default_factory=list)
    collecting_cond: bool = False
    awaiting_else_if: bool = False
    extra_end_ifs: int = 0
    closing_chain: bool = False


@dataclass
class _TableScanState:
    in_proc: bool = False
    paragraph: str = "PROCEDURE DIVISION"
    exec_kind: str = ""
    exec_line: int = 0
    exec_parts: list[str] = field(default_factory=list)
    stack: list[_DecisionFrame] = field(default_factory=list)
    tables: list[dict[str, Any]] = field(default_factory=list)


# ---- Graph loading & target resolution ----


def _find_existing_db(repo: Path) -> Path | None:
    for candidate in (
        workdir.default_db(repo),
        workdir.path(repo, workdir.FLOORPLAN) / ".cache" / "scan.db",
    ):
        if candidate.is_file() and not candidate.is_symlink():
            return candidate
    return None


def _load_scan_compat(db: Path | str) -> ScanData:
    """Load a scan DB directly via ``floorplan.scan_data.load_scan``."""
    return load_scan(db)


def _load_graph(
    repo: Path,
    *,
    graph: dict[str, Any] | None = None,
    db: Path | str | None = None,
) -> dict[str, Any]:
    if graph is not None:
        return graph
    try:
        if db is not None:
            return build_graph(_load_scan_compat(db), repo)
        existing = _find_existing_db(repo)
        if existing is not None:
            return build_graph(_load_scan_compat(existing), repo)
        with tempfile.TemporaryDirectory(prefix="lucille-spec-") as tmpdir:
            tmp_db = Path(tmpdir) / "scan.db"
            scan_api.scan_repository(repo, tmp_db, jobs=1)
            return build_graph(_load_scan_compat(tmp_db), repo)
    except (ScanDataError, OSError) as exc:
        raise SpecError(f"Failed to scan repository {repo}: {exc}") from exc
    except scan_api.DB_ERRORS as exc:
        raise SpecError(f"Failed to read scan database for {repo}: {exc}") from exc


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [item for item in saved.as_list(value) if isinstance(item, dict)]


def _index_files(
    graph: dict[str, Any],
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    files = _dicts(graph.get("files"))
    by_path = {str(f["p"]): f for f in files if isinstance(f.get("p"), str)}
    return by_path, files


def _entry_name(entry: dict[str, Any]) -> str:
    raw = str(entry.get("name") or "").strip()
    return raw or PurePosixPath(str(entry.get("p") or "")).stem


def _all_flows(graph: dict[str, Any]) -> list[dict[str, Any]]:
    return _dicts(graph.get("flows")) + _dicts(graph.get("more_flows"))


def _find_job_flow(
    graph: dict[str, Any], job_path: str, job_name: str
) -> dict[str, Any] | None:
    upper_name = job_name.upper()
    flows = _all_flows(graph)
    for flow in flows:
        if str(flow.get("about") or "") == job_path:
            return flow
    for flow in flows:
        fid = str(flow.get("id") or "").upper()
        title = str(flow.get("title") or "").upper()
        if upper_name and (fid.endswith(f".{upper_name}") or upper_name in title):
            return flow
    return None


def _job_program_paths(
    repo: Path,
    graph: dict[str, Any],
    job_path: str,
    flow: dict[str, Any] | None,
    by_path: dict[str, dict[str, Any]],
) -> list[str]:
    paths: list[str] = []
    seen: set[str] = set()

    def _add(candidate: str) -> None:
        entry = by_path.get(candidate)
        if entry and entry.get("kind") == "program" and candidate not in seen:
            seen.add(candidate)
            paths.append(candidate)

    for link in saved.as_list(graph.get("links")):
        if (
            isinstance(link, dict)
            and link.get("a") == f"f:{job_path}"
            and link.get("k") == "call"
            and str(link.get("b") or "").startswith("f:")
        ):
            _add(str(link["b"])[2:])
    if flow is not None:
        for step in saved.as_list(flow.get("steps")):
            if isinstance(step, dict) and str(step.get("ref") or "").startswith("f:"):
                _add(str(step["ref"])[2:])
    _add_jcl_source_programs(repo, job_path, by_path, _add)
    return paths


def _add_jcl_source_programs(
    repo: Path,
    job_path: str,
    by_path: dict[str, dict[str, Any]],
    add_fn: Any,
) -> None:
    try:
        _rel, lines, _enc = source.read_source_lines(repo, job_path)
    except (source.SourceError, OSError):
        logger.debug(
            "could not read JCL %s for program resolution", job_path, exc_info=True
        )
        return
    analysis = source.extract_analysis(lines, "JCL")
    prog_by_name = {
        _entry_name(entry).upper(): p
        for p, entry in by_path.items()
        if entry.get("kind") == "program"
    }
    for step in analysis.get("steps") or []:
        pgm = str(step.get("pgm") or "").upper()
        if pgm in prog_by_name:
            add_fn(prog_by_name[pgm])


def _resolve_file_entry(
    repo: Path,
    graph: dict[str, Any],
    entry: dict[str, Any],
    by_path: dict[str, dict[str, Any]],
) -> _ResolvedTarget:
    path = str(entry["p"])
    kind = str(entry.get("kind") or "program")
    name = _entry_name(entry)
    summary = str(entry.get("d") or "")
    if kind == "job" or str(entry.get("l") or "").upper() == "JCL":
        flow = _find_job_flow(graph, path, name)
        prog_paths = _job_program_paths(repo, graph, path, flow, by_path)
        all_paths = [path, *prog_paths]
        flow_desc = str(flow.get("description") or "") if flow else ""
        return _ResolvedTarget(
            target=name,
            kind="job",
            primary_path=path,
            program_paths=prog_paths,
            all_paths=all_paths,
            file_entry=entry,
            flow=flow,
            summary=summary or flow_desc,
        )
    prog_paths = [path] if str(entry.get("l") or "").upper() == "COBOL" else []
    return _ResolvedTarget(
        target=name,
        kind=kind,
        primary_path=path,
        program_paths=prog_paths,
        all_paths=[path],
        file_entry=entry,
        summary=summary,
    )


def _match_route(graph: dict[str, Any], needle: str) -> dict[str, Any] | None:
    cleaned = needle[5:].strip() if needle.upper().startswith("TRAN ") else needle
    upper = cleaned.upper()
    for route in _dicts(graph.get("routes")):
        tran_id = str(route.get("p") or "").upper()
        tran_name = str(route.get("name") or "").upper()
        if upper in (tran_id, tran_name):
            return route
    return None


def _resolve_route(
    route: dict[str, Any], by_path: dict[str, dict[str, Any]]
) -> _ResolvedTarget:
    tran_id = str(route.get("p") or route.get("name") or "")
    handler_path = str(route.get("f") or "")
    handler_name = str(route.get("h") or "").upper()
    entry = by_path.get(handler_path)
    if entry is None and handler_name:
        for fpath, cand in by_path.items():
            if _entry_name(cand).upper() == handler_name:
                entry = cand
                handler_path = fpath
                break
    prog_paths = (
        [handler_path]
        if entry is not None and str(entry.get("l") or "").upper() == "COBOL"
        else []
    )
    all_paths = [handler_path] if handler_path else []
    def_info = route.get("def")
    if isinstance(def_info, dict) and isinstance(def_info.get("f"), str):
        def_path = def_info["f"]
        if def_path and def_path not in all_paths:
            all_paths.append(def_path)
    return _ResolvedTarget(
        target=tran_id,
        kind="transaction",
        primary_path=handler_path,
        program_paths=prog_paths,
        all_paths=all_paths,
        file_entry=entry,
        route=route,
        summary=str(route.get("d") or ""),
    )


def _match_flow_target(
    repo: Path,
    graph: dict[str, Any],
    needle: str,
    by_path: dict[str, dict[str, Any]],
) -> _ResolvedTarget | None:
    upper = needle.upper()
    for flow in _all_flows(graph):
        fid = str(flow.get("id") or "")
        title = str(flow.get("title") or "")
        about = str(flow.get("about") or "")
        about_stem = PurePosixPath(about).stem.upper() if about else ""
        if upper not in (fid.upper(), title.upper(), about.upper(), about_stem):
            continue
        if about and about in by_path:
            return _resolve_file_entry(repo, graph, by_path[about], by_path)
        steps = saved.as_list(flow.get("steps"))
        prog_paths = [
            str(s["ref"])[2:]
            for s in steps
            if isinstance(s, dict)
            and str(s.get("ref") or "").startswith("f:")
            and by_path.get(str(s["ref"])[2:], {}).get("kind") == "program"
        ]
        primary = prog_paths[0] if prog_paths else about
        return _ResolvedTarget(
            target=title or fid,
            kind="job",
            primary_path=primary,
            program_paths=prog_paths,
            all_paths=list(dict.fromkeys([*([about] if about else []), *prog_paths])),
            file_entry=by_path.get(primary),
            flow=flow,
            summary=str(flow.get("description") or ""),
        )
    return None


def _match_file_by_path(
    files: list[dict[str, Any]], norm: str
) -> dict[str, Any] | None:
    lower = norm.lower()
    for entry in files:
        if str(entry.get("p") or "") == norm:
            return entry
    for entry in files:
        if str(entry.get("p") or "").lower() == lower:
            return entry
    return None


def _match_file_by_name(
    files: list[dict[str, Any]], upper: str, kinds: tuple[str, ...] | None = None
) -> dict[str, Any] | None:
    for entry in files:
        if kinds is not None and str(entry.get("kind") or "") not in kinds:
            continue
        path = str(entry.get("p") or "")
        stem = PurePosixPath(path).stem.upper()
        name = _entry_name(entry).upper()
        if upper in (name, stem, PurePosixPath(path).name.upper()):
            return entry
    return None


def _resolve_target(repo: Path, graph: dict[str, Any], target: str) -> _ResolvedTarget:
    needle = target.strip()
    if not needle:
        raise SpecError("Target name or path must not be empty.")
    by_path, files = _index_files(graph)
    norm = needle.replace("\\", "/").lstrip("./")
    exact = _match_file_by_path(files, norm)
    if exact is not None:
        return _resolve_file_entry(repo, graph, exact, by_path)
    route = _match_route(graph, needle)
    if route is not None:
        return _resolve_route(route, by_path)
    upper = needle.upper()
    for kinds in (("program",), ("job",), None):
        matched = _match_file_by_name(files, upper, kinds)
        if matched is not None:
            return _resolve_file_entry(repo, graph, matched, by_path)
    flow_hit = _match_flow_target(repo, graph, needle, by_path)
    if flow_hit is not None:
        return flow_hit
    raise SpecError(f"Unknown target {target!r}: not found in workspace graph.")


# ---- Overview & Entry Points ----


def _collect_callers(
    graph: dict[str, Any],
    primary_path: str,
    by_path: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    callers: list[dict[str, Any]] = []
    seen: set[str] = set()
    target_ref = f"f:{primary_path}"
    for link in _dicts(graph.get("links")):
        if link.get("b") != target_ref or link.get("k") not in ("call", "import"):
            continue
        src = str(link.get("a") or "")
        if not src.startswith("f:") or src[2:] in seen:
            continue
        src_path = src[2:]
        seen.add(src_path)
        entry = by_path.get(src_path) or {}
        callers.append(
            {
                "name": _entry_name(entry) or PurePosixPath(src_path).stem,
                "path": src_path,
                "kind": str(entry.get("kind") or link.get("k") or ""),
            }
        )
    return callers


def _collect_transactions(
    graph: dict[str, Any], resolved: _ResolvedTarget
) -> list[dict[str, Any]]:
    txns: list[dict[str, Any]] = []
    seen: set[str] = set()
    target_paths = set(resolved.all_paths)
    target_names = {resolved.target.upper()}
    if resolved.file_entry:
        target_names.add(_entry_name(resolved.file_entry).upper())
    for route in _dicts(graph.get("routes")):
        tid = str(route.get("p") or "")
        rpath = str(route.get("f") or "")
        rhandler = str(route.get("h") or "").upper()
        matched = (
            route is resolved.route or rpath in target_paths or rhandler in target_names
        )
        if not matched or tid in seen:
            continue
        seen.add(tid)
        def_info = saved.as_dict(route.get("def"))
        def_anchor = (
            f"{def_info['f']}:{def_info.get('l') or 1}" if def_info.get("f") else ""
        )
        txns.append(
            {
                "id": tid,
                "name": str(route.get("name") or f"Transaction {tid}"),
                "program": str(route.get("h") or ""),
                "path": rpath,
                "definition": def_anchor,
            }
        )
    return txns


def _collect_screens(
    graph: dict[str, Any],
    resolved: _ResolvedTarget,
    by_path: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    screens: list[dict[str, Any]] = []
    seen: set[str] = set()
    target_paths = set(resolved.all_paths)
    for scr in _dicts(graph.get("screens")):
        if not _screen_matches(scr, resolved, target_paths):
            continue
        for item in _screen_entries(scr, by_path):
            key = f"{item['name']}|{item['path']}"
            if key not in seen:
                seen.add(key)
                screens.append(item)
    for link in _dicts(graph.get("links")):
        src, dst = str(link.get("a") or ""), str(link.get("b") or "")
        if not (
            src.startswith("f:") and src[2:] in target_paths and dst.startswith("f:")
        ):
            continue
        dst_entry = by_path.get(dst[2:])
        if dst_entry and dst_entry.get("kind") == "bms":
            name = _entry_name(dst_entry)
            key = f"{name}|{dst[2:]}"
            if key not in seen:
                seen.add(key)
                screens.append(
                    {
                        "name": name,
                        "mapset": name,
                        "path": dst[2:],
                        "title": str(dst_entry.get("d") or ""),
                    }
                )
    return screens


def _screen_matches(
    scr: dict[str, Any], resolved: _ResolvedTarget, target_paths: set[str]
) -> bool:
    if resolved.route:
        url = str(scr.get("url") or "").upper()
        if url == f"TRAN {resolved.target.upper()}":
            return True
    if str(scr.get("file") or "") in target_paths:
        return True
    return any(
        str(item.get("id") or "")[2:] in target_paths
        for item in _dicts(scr.get("behind"))
    )


def _screen_entries(
    scr: dict[str, Any], by_path: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    title = str(scr.get("name") or "")
    for bms in _dicts(scr.get("bms_maps")):
        mapset = str(bms.get("mapset") or "")
        bms_path = str(bms.get("file") or "")
        out.append(
            {
                "name": mapset or str(bms.get("map") or title),
                "mapset": mapset,
                "map": str(bms.get("map") or ""),
                "path": bms_path,
                "title": title,
                "fieldCount": len(saved.as_list(bms.get("fields"))),
            }
        )
    if out:
        return out
    for item in _dicts(scr.get("behind")):
        ref = str(item.get("id") or "")
        entry = by_path.get(ref[2:]) if ref.startswith("f:") else None
        if entry and entry.get("kind") == "bms":
            name = _entry_name(entry)
            out.append(
                {
                    "name": name,
                    "mapset": name,
                    "path": ref[2:],
                    "title": title,
                }
            )
    return out


def _crud_step_datasets(
    step: dict[str, Any], stores: list[dict[str, Any]]
) -> list[str]:
    names: list[str] = []
    for cell in _dicts(step.get("cells")):
        s_idx = int(cell.get("store", -1))
        if 0 <= s_idx < len(stores) and stores[s_idx].get("kind") == "dataset":
            name = str(stores[s_idx].get("name") or "")
            if name and name not in names:
                names.append(name)
    return names


def _collect_batch_steps(
    repo: Path,
    graph: dict[str, Any],
    resolved: _ResolvedTarget,
    by_path: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    if resolved.kind == "job":
        return _job_steps(repo, resolved, by_path)
    steps: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    target_names = {resolved.target.upper()}
    if resolved.file_entry:
        target_names.add(_entry_name(resolved.file_entry).upper())
    target_paths = set(resolved.program_paths or resolved.all_paths)
    crud = saved.as_dict(graph.get("crud"))
    members = _dicts(crud.get("members"))
    stores = _dicts(crud.get("stores"))
    for st in _dicts(crud.get("steps")):
        pgm = str(st.get("program") or "").upper()
        pgm_ref = str(st.get("program_ref") or "")
        if pgm not in target_names and pgm_ref[2:] not in target_paths:
            continue
        m_idx = int(st.get("member", -1))
        m_ref = (
            str(members[m_idx].get("ref") or "") if 0 <= m_idx < len(members) else ""
        )
        job_path = m_ref[2:] if m_ref.startswith("f:") else ""
        job_name = str(st.get("job") or PurePosixPath(job_path).stem)
        step_name = str(st.get("step") or "")
        key = (job_name, step_name)
        if key not in seen:
            seen.add(key)
            steps.append(
                {
                    "job": job_name,
                    "jobPath": job_path,
                    "step": step_name,
                    "program": pgm,
                    "programPath": pgm_ref[2:]
                    if pgm_ref.startswith("f:")
                    else resolved.primary_path,
                    "datasets": _crud_step_datasets(st, stores),
                }
            )
    _append_caller_job_steps(graph, target_paths, by_path, steps, seen)
    return steps


def _append_caller_job_steps(
    graph: dict[str, Any],
    target_paths: set[str],
    by_path: dict[str, dict[str, Any]],
    steps: list[dict[str, Any]],
    seen: set[tuple[str, str]],
) -> None:
    for link in _dicts(graph.get("links")):
        if link.get("k") != "call":
            continue
        src, dst = str(link.get("a") or ""), str(link.get("b") or "")
        if not (
            src.startswith("f:") and dst.startswith("f:") and dst[2:] in target_paths
        ):
            continue
        src_entry = by_path.get(src[2:])
        if not src_entry or src_entry.get("kind") != "job":
            continue
        job_name = _entry_name(src_entry)
        if any(k[0] == job_name for k in seen):
            continue
        seen.add((job_name, ""))
        steps.append(
            {
                "job": job_name,
                "jobPath": src[2:],
                "step": "",
                "program": _entry_name(by_path.get(dst[2:], {})),
                "programPath": dst[2:],
                "datasets": [],
            }
        )


def _job_steps(
    repo: Path,
    resolved: _ResolvedTarget,
    by_path: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    prog_by_name = {
        _entry_name(e).upper(): p
        for p, e in by_path.items()
        if e.get("kind") == "program"
    }
    if resolved.primary_path:
        try:
            _rel, lines, _enc = source.read_source_lines(repo, resolved.primary_path)
            jcl_steps = source.extract_analysis(lines, "JCL").get("steps") or []
            if jcl_steps:
                return [
                    {
                        "job": resolved.target,
                        "jobPath": resolved.primary_path,
                        "step": str(st.get("step") or ""),
                        "program": str(st.get("pgm") or st.get("proc") or ""),
                        "programPath": prog_by_name.get(
                            str(st.get("pgm") or "").upper(), ""
                        ),
                        "line": int(st.get("line") or 0),
                        "datasets": [
                            str(d.get("dsn") or d.get("dd") or "")
                            for d in _dicts(st.get("dds"))
                            if d.get("dsn") or d.get("dd")
                        ],
                    }
                    for st in jcl_steps
                ]
        except (source.SourceError, OSError):
            logger.debug(
                "could not analyze JCL %s for batch steps",
                resolved.primary_path,
                exc_info=True,
            )
    if resolved.flow is not None:
        return [
            {
                "job": resolved.target,
                "jobPath": resolved.primary_path,
                "step": f"STEP{idx}",
                "program": PurePosixPath(str(s.get("ref") or "")[2:]).stem,
                "programPath": str(s.get("ref") or "")[2:]
                if str(s.get("ref") or "").startswith("f:")
                else "",
                "note": str(s.get("note") or ""),
                "datasets": [],
            }
            for idx, s in enumerate(_dicts(resolved.flow.get("steps")), 1)
        ]
    return []


def _build_overview(
    repo: Path,
    graph: dict[str, Any],
    resolved: _ResolvedTarget,
    by_path: dict[str, dict[str, Any]],
    analyses: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    primary = resolved.file_entry or {}
    loc = sum(int(by_path.get(p, {}).get("loc") or 0) for p in resolved.all_paths)
    lang = str(primary.get("l") or ("JCL" if resolved.kind == "job" else "COBOL"))
    code_entry = saved.as_dict(
        saved.as_dict(graph.get("code")).get(resolved.primary_path)
    )
    complexity = saved.as_dict(code_entry.get("complexity"))
    if not complexity and resolved.primary_path in analyses:
        paras = analyses[resolved.primary_path].get("paragraphs") or []
        if paras:
            worst = max(paras, key=lambda p: int(p.get("complexity") or 1))
            complexity = {
                "max": int(worst.get("complexity") or 1),
                "total": sum(int(p.get("complexity") or 1) for p in paras),
                "procedures": len(paras),
                "worst": str(worst.get("name") or ""),
            }
    return {
        "target": resolved.target,
        "kind": resolved.kind,
        "paths": resolved.all_paths,
        "primaryPath": resolved.primary_path,
        "language": lang,
        "loc": loc,
        "summary": resolved.summary or f"{lang} {resolved.kind} {resolved.target}.",
        "complexity": complexity,
        "entryPoints": {
            "callers": _collect_callers(graph, resolved.primary_path, by_path),
            "transactions": _collect_transactions(graph, resolved),
            "screens": _collect_screens(graph, resolved, by_path),
            "batchSteps": _collect_batch_steps(repo, graph, resolved, by_path),
        },
    }


# ---- Inputs & Outputs ----


def _format_symbol_item(sym: dict[str, Any]) -> dict[str, Any]:
    path = str(sym.get("path") or "")
    from_copy = bool(sym.get("fromCopybook"))
    return {
        "name": str(sym.get("name") or ""),
        "level": str(sym.get("level") or ""),
        "section": str(sym.get("section") or ""),
        "pic": str(sym.get("pic") or ""),
        "usage": str(sym.get("usage") or ""),
        "value": str(sym.get("value") or ""),
        "parent": str(sym.get("parent") or ""),
        "path": path,
        "line": int(sym.get("line") or 0),
        "anchor": f"{path}:{int(sym.get('line') or 0)}" if path else "",
        "fromCopybook": from_copy,
        "copybook": PurePosixPath(path).stem.upper() if from_copy and path else "",
        "conditions": [
            {
                "name": str(c.get("name") or ""),
                "value": str(c.get("value") or ""),
                "line": int(c.get("line") or 0),
            }
            for c in saved.as_list(sym.get("conditions"))
            if isinstance(c, dict)
        ],
    }


def _collect_data_structures(
    repo: Path,
    graph: dict[str, Any],
    program_paths: list[str],
) -> tuple[dict[str, list[dict[str, Any]]], list[str]]:
    linkage: list[dict[str, Any]] = []
    file_sec: list[dict[str, Any]] = []
    working: list[dict[str, Any]] = []
    copybooks: list[str] = []
    seen_copy: set[str] = set()
    for path in program_paths:
        try:
            payload = source_extra.read_source_symbols(repo, graph, path)
        except (source.SourceError, OSError):
            logger.debug("could not read symbols for %s", path, exc_info=True)
            continue
        for cpy in saved.as_list(payload.get("copybooksLoaded")):
            cpy_str = str(cpy)
            if cpy_str and cpy_str not in seen_copy:
                seen_copy.add(cpy_str)
                copybooks.append(cpy_str)
        _partition_symbols(payload.get("symbols") or {}, linkage, file_sec, working)
    return (
        {
            "linkage": linkage,
            "file": file_sec,
            "workingStorage": working[:MAX_WS_ITEMS],
        },
        copybooks,
    )


def _partition_symbols(
    symbols: dict[str, Any],
    linkage: list[dict[str, Any]],
    file_sec: list[dict[str, Any]],
    working: list[dict[str, Any]],
) -> None:
    ws_priority: list[dict[str, Any]] = []
    ws_other: list[dict[str, Any]] = []
    for sym in symbols.values():
        if not isinstance(sym, dict) or str(sym.get("level") or "") == "88":
            continue
        item = _format_symbol_item(sym)
        sec = item["section"].upper()
        if sec == "LINKAGE":
            linkage.append(item)
        elif sec == "FILE":
            file_sec.append(item)
        elif sec in ("WORKING-STORAGE", "LOCAL-STORAGE", ""):
            if (
                item["level"] in ("01", "77")
                or item["conditions"]
                or item["fromCopybook"]
            ):
                ws_priority.append(item)
            elif item["pic"]:
                ws_other.append(item)
    working.extend(ws_priority)
    working.extend(ws_other)


def _collect_crud_io(
    graph: dict[str, Any],
    target_paths: set[str],
    db2_map: dict[str, dict[str, Any]],
    ds_map: dict[str, dict[str, Any]],
) -> None:
    crud = saved.as_dict(graph.get("crud"))
    members = _dicts(crud.get("members"))
    stores = _dicts(crud.get("stores"))
    target_refs = {f"f:{p}" for p in target_paths}
    member_idxs = {
        idx for idx, m in enumerate(members) if str(m.get("ref") or "") in target_refs
    }
    if not member_idxs:
        return
    for cell in saved.as_list(crud.get("cells")):
        if not (isinstance(cell, list) and len(cell) >= 3):
            continue
        m_idx, s_idx, letters = cell[0], cell[1], str(cell[2] or "")
        if m_idx not in member_idxs or not (0 <= s_idx < len(stores)):
            continue
        store = stores[s_idx]
        kind = str(store.get("kind") or "").lower()
        name = str(store.get("name") or "").upper()
        if not name:
            continue
        if kind in ("db2", "table", "view"):
            slot = db2_map.setdefault(
                name, {"name": name, "operations": [], "access": "", "lines": []}
            )
            slot["access"] = _merge_crud_letters(str(slot["access"]), letters)
        else:
            slot = ds_map.setdefault(
                name,
                {
                    "name": name,
                    "dd": "",
                    "fileName": "",
                    "access": "",
                    "operations": [],
                    "lines": [],
                },
            )
            slot["access"] = _merge_crud_letters(str(slot["access"]), letters)


def _merge_crud_letters(existing: str, added: str) -> str:
    combined = set(existing) | set(added)
    return "".join(ch for ch in "CRUD" if ch in combined)


def _op_to_crud(op: str) -> str:
    up = op.upper()
    if up in ("INSERT", "WRITE"):
        return "C"
    if up in ("UPDATE", "REWRITE", "MERGE"):
        return "U"
    if up == "DELETE":
        return "D"
    return "R"


def _build_inputs_outputs(
    repo: Path,
    graph: dict[str, Any],
    resolved: _ResolvedTarget,
    analyses: dict[str, dict[str, Any]],
    screens: list[dict[str, Any]],
) -> dict[str, Any]:
    structures, copybooks = _collect_data_structures(
        repo, graph, resolved.program_paths
    )
    db2_map: dict[str, dict[str, Any]] = {}
    ds_map: dict[str, dict[str, Any]] = {}
    _collect_crud_io(graph, set(resolved.all_paths), db2_map, ds_map)
    for path, analysis in analyses.items():
        _merge_analysis_io(path, analysis, db2_map, ds_map)
    return {
        "dataStructures": structures,
        "copybooks": copybooks,
        "db2Tables": sorted(db2_map.values(), key=lambda x: str(x["name"])),
        "datasets": sorted(ds_map.values(), key=lambda x: str(x["name"])),
        "bmsMaps": screens,
    }


def _merge_analysis_io(
    path: str,
    analysis: dict[str, Any],
    db2_map: dict[str, dict[str, Any]],
    ds_map: dict[str, dict[str, Any]],
) -> None:
    for sql in _dicts(analysis.get("sqlOps")):
        tbl = str(sql.get("table") or "").upper()
        if not tbl:
            continue
        op = str(sql.get("op") or "SELECT").upper()
        slot = db2_map.setdefault(
            tbl, {"name": tbl, "operations": [], "access": "", "lines": []}
        )
        if op not in slot["operations"]:
            slot["operations"].append(op)
        slot["access"] = _merge_crud_letters(str(slot["access"]), _op_to_crud(op))
        slot["lines"].append(f"{path}:{int(sql.get('line') or 0)}")
    assign_dd = {
        str(a.get("fileName") or "").upper(): str(a.get("dd") or "").upper()
        for a in _dicts(analysis.get("assigns"))
        if a.get("fileName")
    }
    for fop in _dicts(analysis.get("fileOps")):
        fname = str(fop.get("fileName") or "").upper()
        if not fname:
            continue
        dd = assign_dd.get(fname, "")
        key = dd or fname
        op = str(fop.get("op") or "READ").upper()
        slot = ds_map.setdefault(
            key,
            {
                "name": key,
                "dd": dd,
                "fileName": fname,
                "access": "",
                "operations": [],
                "lines": [],
            },
        )
        slot["fileName"] = slot["fileName"] or fname
        slot["dd"] = slot["dd"] or dd
        if op not in slot["operations"]:
            slot["operations"].append(op)
        if op != "OPEN":
            slot["access"] = _merge_crud_letters(str(slot["access"]), _op_to_crud(op))
        slot["lines"].append(f"{path}:{int(fop.get('line') or 0)}")
    for dd_row in _dicts(analysis.get("dds")):
        dsn = str(dd_row.get("dsn") or "").upper()
        dd = str(dd_row.get("dd") or "").upper()
        key = dsn or dd
        if not key:
            continue
        mode = str(dd_row.get("mode") or "read").lower()
        op = (
            "WRITE" if mode == "write" else ("READ/WRITE" if mode == "both" else "READ")
        )
        slot = ds_map.setdefault(
            key,
            {
                "name": key,
                "dd": dd,
                "fileName": "",
                "access": "",
                "operations": [],
                "lines": [],
            },
        )
        slot["dd"] = slot["dd"] or dd
        if op not in slot["operations"]:
            slot["operations"].append(op)
        letters = "C" if mode == "write" else ("RU" if mode == "both" else "R")
        slot["access"] = _merge_crud_letters(str(slot["access"]), letters)
        slot["lines"].append(f"{path}:{int(dd_row.get('line') or 0)}")


# ---- Business Rules (CHECK / CALC) ----


def _extract_live_rules(
    lines: list[str], path: str
) -> tuple[list[list[Any]], dict[str, int]]:
    text = "\n".join(lines)
    try:
        parsed = cobol_api.parse_cobol(text, filename=path)
        if parsed.ast is None:
            return [], {"validation": 0, "calculation": 0, "decision": 0}
        report = cobol_api.BusinessRuleExtractor().analyze(parsed.ast).to_dict()
    except Exception:
        logger.debug("live business rule extraction failed for %s", path, exc_info=True)
        return [], {"validation": 0, "calculation": 0, "decision": 0}
    rows: list[list[Any]] = []
    seen: set[str] = set()
    live_rules = [r for r in report.get("rules") or [] if not r.get("in_dead_code")]
    for kind in ("validation", "calculation"):
        for rule in live_rules:
            if rule.get("kind") != kind:
                continue
            written = rule.get("formula") or rule.get("condition") or ""
            label = ("Checks " if kind == "validation" else "Calculates ") + str(
                written
            )
            if not written or label in seen:
                continue
            seen.add(label)
            line = int((rule.get("location") or {}).get("line") or 0)
            para = str(rule.get("procedure") or "")
            rows.append([label, kind, line, "code", para, ""])
    counts = {
        "validation": sum(1 for r in rows if r[1] == "validation"),
        "calculation": sum(1 for r in rows if r[1] == "calculation"),
        "decision": sum(1 for r in live_rules if r.get("kind") == "decision"),
    }
    return rows, counts


def _build_rules(
    graph: dict[str, Any],
    program_paths: list[str],
    source_lines: dict[str, list[str]],
) -> dict[str, Any]:
    validations: list[dict[str, Any]] = []
    calculations: list[dict[str, Any]] = []
    counts = {"validation": 0, "calculation": 0, "decision": 0}
    graph_rules = saved.as_dict(graph.get("rules"))
    for path in program_paths:
        entry = saved.as_dict(graph_rules.get(path))
        rows = saved.as_list(entry.get("rules"))
        entry_counts = saved.as_dict(entry.get("counts"))
        if not rows and path in source_lines:
            rows, entry_counts = _extract_live_rules(source_lines[path], path)
        for key in counts:
            counts[key] += int(entry_counts.get(key) or 0)
        for row in rows:
            if not (isinstance(row, list) and len(row) >= 5):
                continue
            text_val, kind = str(row[0]), str(row[1])
            line = int(row[2] or 0)
            src = str(row[3] or "code")
            para = str(row[4] or "")
            book = str(row[5] or "") if len(row) > 5 else ""
            if kind == "validation":
                idx = len(validations) + 1
                validations.append(
                    {
                        "id": f"CHK-{idx:02d}",
                        "tag": "CHECK",
                        "text": text_val,
                        "source": src,
                        "path": path,
                        "line": line,
                        "anchor": f"{path}:{line}",
                        "paragraph": para,
                        "copybook": book,
                    }
                )
            elif kind == "calculation":
                idx = len(calculations) + 1
                calculations.append(
                    {
                        "id": f"CALC-{idx:02d}",
                        "tag": "CALC",
                        "text": text_val,
                        "source": src,
                        "path": path,
                        "line": line,
                        "anchor": f"{path}:{line}",
                        "paragraph": para,
                        "copybook": book,
                    }
                )
    counts["validation"] = max(counts["validation"], len(validations))
    counts["calculation"] = max(counts["calculation"], len(calculations))
    return {
        "validations": validations,
        "calculations": calculations,
        "counts": counts,
    }


# ---- Automated Decision Tables (O(N)) ----


def _clean_text(text: str) -> str:
    return " ".join(text.split()).rstrip(".").strip()


def _strip_end_period(code: str) -> tuple[str, bool]:
    masked = _STR_MASK_RE.sub(lambda m: " " * len(m.group(0)), code)
    has_period = bool(_PERIOD_END_RE.search(masked))
    if not has_period:
        return code, False
    return code.rstrip().rstrip("."), True


def _truncate_action(text: str) -> str:
    cleaned = _clean_text(text)
    if len(cleaned) <= MAX_ACTION_CHARS:
        return cleaned
    return cleaned[: MAX_ACTION_CHARS - 3] + "..."


def _append_action(frame: _DecisionFrame, text: str) -> None:
    cleaned = _truncate_action(text)
    if not cleaned:
        return
    if frame.pending_whens:
        cond = " OR ".join(c for c, _ in frame.pending_whens)
        first_line = frame.pending_whens[0][1]
        frame.rows.append({"condition": cond, "actions": [], "line": first_line})
        frame.pending_whens.clear()
    if frame.rows:
        frame.rows[-1]["actions"].append(cleaned)


def _finalize_frame(
    frame: _DecisionFrame, path: str, tables: list[dict[str, Any]]
) -> None:
    if frame.pending_whens:
        cond = " OR ".join(c for c, _ in frame.pending_whens)
        first_line = frame.pending_whens[0][1]
        frame.rows.append({"condition": cond, "actions": [], "line": first_line})
        frame.pending_whens.clear()
    if frame.kind == "IF" and len(frame.rows) < 2:
        return
    if not frame.rows:
        return
    tables.append(
        {
            "paragraph": frame.paragraph,
            "line": frame.line,
            "path": path,
            "anchor": f"{path}:{frame.line}" if path else str(frame.line),
            "subject": frame.subject,
            "columns": ["Condition", "Outcome / Actions", "Line"],
            "rows": [
                {
                    "condition": str(r["condition"]),
                    "actions": list(r["actions"]) or ["(no-op)"],
                    "line": int(r["line"]),
                }
                for r in frame.rows
            ],
        }
    )


def _close_all_frames(state: _TableScanState, path: str) -> None:
    while state.stack:
        _finalize_frame(state.stack.pop(), path, state.tables)


def _close_closing_chains(state: _TableScanState, path: str) -> None:
    while state.stack and state.stack[-1].closing_chain:
        _finalize_frame(state.stack.pop(), path, state.tables)


def _consume_exec_for_tables(
    code: str, lineno: int, state: _TableScanState
) -> tuple[bool, str]:
    if state.exec_kind:
        if _END_EXEC_RE.search(code):
            before = _END_EXEC_RE.split(code, maxsplit=1)[0]
            state.exec_parts.append(before)
            stmt = f"EXEC {state.exec_kind} {_clean_text(' '.join(state.exec_parts))}"
            state.exec_kind = ""
            state.exec_parts = []
            if state.stack:
                _append_action(state.stack[-1], stmt)
            return True, ""
        state.exec_parts.append(code)
        return True, ""
    m_exec = _EXEC_START_RE.match(code)
    if not m_exec:
        return False, code
    if _END_EXEC_RE.search(code):
        stmt = _clean_text(code)
        if state.stack:
            _append_action(state.stack[-1], stmt)
        return True, ""
    state.exec_kind = m_exec.group(1).upper()
    state.exec_line = lineno
    state.exec_parts = [code[m_exec.end() :]]
    return True, ""


def _handle_evaluate_line(
    m_eval: re.Match[str], lineno: int, state: _TableScanState
) -> None:
    subj = _clean_text(m_eval.group(1))
    if state.stack:
        _append_action(state.stack[-1], f"EVALUATE {subj} (L{lineno})")
    state.stack.append(
        _DecisionFrame(
            kind="EVALUATE",
            paragraph=state.paragraph,
            line=lineno,
            subject=subj,
        )
    )


def _handle_when_line(
    m_when: re.Match[str], lineno: int, state: _TableScanState
) -> None:
    if not state.stack or state.stack[-1].kind != "EVALUATE":
        return
    frame = state.stack[-1]
    cond = _clean_text(m_when.group(1))
    frame.pending_whens.append((cond, lineno))
    frame.collecting_cond = True


def _handle_if_line(m_if: re.Match[str], lineno: int, state: _TableScanState) -> None:
    cond = _clean_text(m_if.group(1))
    if (
        state.stack
        and state.stack[-1].kind == "IF"
        and state.stack[-1].awaiting_else_if
    ):
        top = state.stack[-1]
        top.awaiting_else_if = False
        top.extra_end_ifs += 1
        top.rows.append({"condition": cond, "actions": [], "line": lineno})
        top.collecting_cond = True
        return
    if state.stack:
        _append_action(state.stack[-1], f"IF {cond} (L{lineno})")
    frame = _DecisionFrame(
        kind="IF",
        paragraph=state.paragraph,
        line=lineno,
        subject=f"IF {cond}",
        rows=[{"condition": cond, "actions": [], "line": lineno}],
        collecting_cond=True,
    )
    state.stack.append(frame)


def _handle_else_line(code: str, lineno: int, state: _TableScanState) -> None:
    if not state.stack or state.stack[-1].kind != "IF":
        return
    top = state.stack[-1]
    top.collecting_cond = False
    m_eif = _ELSE_IF_RE.match(code)
    if m_eif:
        cond = _clean_text(m_eif.group(1))
        top.awaiting_else_if = False
        top.extra_end_ifs += 1
        top.rows.append({"condition": cond, "actions": [], "line": lineno})
        top.collecting_cond = True
        return
    m_else = _ELSE_RE.match(code)
    tail = _clean_text(m_else.group(1)) if m_else else ""
    if tail:
        top.awaiting_else_if = False
        top.rows.append({"condition": "ELSE", "actions": [tail], "line": lineno})
    else:
        top.awaiting_else_if = True


def _handle_end_if(state: _TableScanState, path: str) -> None:
    if not state.stack or state.stack[-1].kind != "IF":
        return
    top = state.stack[-1]
    if top.extra_end_ifs > 0:
        top.extra_end_ifs -= 1
        top.closing_chain = True
        return
    _finalize_frame(state.stack.pop(), path, state.tables)


def _handle_decision_body_line(code: str, lineno: int, state: _TableScanState) -> None:
    if not state.stack:
        return
    top = state.stack[-1]
    if top.awaiting_else_if:
        top.awaiting_else_if = False
        top.rows.append({"condition": "ELSE", "actions": [], "line": lineno})
    if top.collecting_cond:
        if _COND_CONT_RE.match(code) and not _STMT_VERB_RE.match(code):
            extra = _clean_text(code)
            if top.pending_whens:
                prev_c, prev_l = top.pending_whens[-1]
                top.pending_whens[-1] = (f"{prev_c} {extra}", prev_l)
            elif top.rows:
                top.rows[-1]["condition"] = f"{top.rows[-1]['condition']} {extra}"
            return
        top.collecting_cond = False
    if not _STMT_VERB_RE.match(code) and top.rows and top.rows[-1]["actions"]:
        top.rows[-1]["actions"][-1] = _truncate_action(
            f"{top.rows[-1]['actions'][-1]} {_clean_text(code)}"
        )
        return
    _append_action(top, code)


def _process_table_code_line(
    raw_code: str, lineno: int, path: str, state: _TableScanState
) -> None:
    code, ended_period = _strip_end_period(raw_code)
    consumed, code = _consume_exec_for_tables(code, lineno, state)
    if consumed or not code.strip():
        if ended_period and not state.exec_kind:
            _close_all_frames(state, path)
        return
    if _END_IF_RE.match(code):
        _handle_end_if(state, path)
    elif _END_EVALUATE_RE.match(code):
        if state.stack and state.stack[-1].kind == "EVALUATE":
            _finalize_frame(state.stack.pop(), path, state.tables)
    else:
        _close_closing_chains(state, path)
        _dispatch_decision_line(code, lineno, state)
    if ended_period:
        _close_all_frames(state, path)


def _dispatch_decision_line(code: str, lineno: int, state: _TableScanState) -> None:
    m_eval = _EVALUATE_RE.match(code)
    if m_eval:
        _handle_evaluate_line(m_eval, lineno, state)
        return
    m_when = _WHEN_RE.match(code)
    if m_when:
        _handle_when_line(m_when, lineno, state)
        return
    if _ELSE_RE.match(code):
        _handle_else_line(code, lineno, state)
        return
    m_if = _IF_RE.match(code)
    if m_if:
        _handle_if_line(m_if, lineno, state)
        return
    _handle_decision_body_line(code, lineno, state)


def extract_decision_tables(lines: list[str], path: str = "") -> list[dict[str, Any]]:
    """Extract COBOL ``EVALUATE`` and structured ``IF / ELSE IF / ELSE`` decision tables in O(N)."""
    state = _TableScanState()
    for lineno, code in source.cobol_code_lines(lines):
        if not code.strip():
            continue
        m_div = _COBOL_DIV_RE.match(code)
        if m_div:
            _close_all_frames(state, path)
            state.in_proc = m_div.group(1).upper() == "PROCEDURE"
            continue
        if not state.in_proc:
            continue
        m_sec = _COBOL_SEC_RE.match(code)
        if m_sec:
            _close_all_frames(state, path)
            state.paragraph = m_sec.group(1)
            continue
        m_para = _COBOL_PARA_RE.match(code)
        if (
            m_para
            and not state.exec_kind
            and m_para.group(1).upper() not in _COBOL_NON_PARAS
        ):
            _close_all_frames(state, path)
            state.paragraph = m_para.group(1)
            continue
        _process_table_code_line(code, lineno, path, state)
    _close_all_frames(state, path)
    state.tables.sort(key=lambda t: int(t["line"]))
    return state.tables


# ---- Error Codes & Side Effects ----


def _enclosing_paragraph(paragraphs: list[dict[str, Any]], lineno: int) -> str:
    current = "PROCEDURE DIVISION"
    for para in paragraphs:
        if int(para.get("line") or 0) <= lineno:
            current = str(para.get("name") or current)
        else:
            break
    return current


def _is_error_assignment(raw_src: str, target: str) -> tuple[bool, str]:
    target_up = target.upper()
    if not _ERR_TARGET_RE.search(target_up):
        return False, ""
    stripped = raw_src.strip()
    is_quoted = (stripped.startswith("'") and stripped.endswith("'")) or (
        stripped.startswith('"') and stripped.endswith('"')
    )
    val = stripped[1:-1].strip() if is_quoted else stripped.upper()
    if val.upper() in _BENIGN_LITS:
        return False, ""
    if _ERR_LIT_RE.match(val):
        return True, val
    if _STRICT_ERR_TARGET_RE.search(target_up) and (
        is_quoted or re.fullmatch(r"[+-]?\d+", val) is not None
    ):
        return True, val
    return False, ""


def _extract_error_codes(
    lines: list[str], path: str, paragraphs: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    in_proc = False
    found: list[dict[str, Any]] = []
    seen: set[tuple[int, str, str]] = set()
    for lineno, code in source.cobol_code_lines(lines):
        m_div = _COBOL_DIV_RE.match(code)
        if m_div:
            in_proc = m_div.group(1).upper() == "PROCEDURE"
            continue
        if not in_proc:
            continue
        para = _enclosing_paragraph(paragraphs, lineno)
        for m in _MOVE_ERR_RE.finditer(code):
            raw_src = m.group(1)
            for raw_tgt in re.split(r"[\s,]+", m.group(2).rstrip(".")):
                tgt = raw_tgt.strip().upper()
                if not tgt or tgt in ("END-IF", "END-EVALUATE", "ELSE"):
                    continue
                ok, val = _is_error_assignment(raw_src, tgt)
                if ok and (lineno, tgt, val) not in seen:
                    seen.add((lineno, tgt, val))
                    found.append(
                        {
                            "code": val,
                            "target": tgt,
                            "paragraph": para,
                            "path": path,
                            "line": lineno,
                            "anchor": f"{path}:{lineno}",
                            "statement": _clean_text(code),
                        }
                    )
        for m_set in _SET_ERR_RE.finditer(code):
            cond_name = m_set.group(1).upper()
            if (
                _SET_ERR_NAME_RE.search(cond_name)
                and (lineno, cond_name, cond_name) not in seen
            ):
                seen.add((lineno, cond_name, cond_name))
                found.append(
                    {
                        "code": cond_name,
                        "target": cond_name,
                        "paragraph": para,
                        "path": path,
                        "line": lineno,
                        "anchor": f"{path}:{lineno}",
                        "statement": _clean_text(code),
                    }
                )
    return found


def _build_error_codes_and_side_effects(
    resolved: _ResolvedTarget,
    source_lines: dict[str, list[str]],
    analyses: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    error_codes: list[dict[str, Any]] = []
    sql_ops: list[dict[str, Any]] = []
    file_ops: list[dict[str, Any]] = []
    ext_calls: list[dict[str, Any]] = []
    dynamics: list[dict[str, Any]] = []
    for path in resolved.all_paths:
        analysis = analyses.get(path) or {}
        paras = _dicts(analysis.get("paragraphs"))
        if path in resolved.program_paths and path in source_lines:
            error_codes.extend(_extract_error_codes(source_lines[path], path, paras))
        assign_dd = {
            str(a.get("fileName") or "").upper(): str(a.get("dd") or "").upper()
            for a in _dicts(analysis.get("assigns"))
        }
        for sql in _dicts(analysis.get("sqlOps")):
            line = int(sql.get("line") or 0)
            sql_ops.append(
                {
                    "operation": str(sql.get("op") or ""),
                    "table": str(sql.get("table") or ""),
                    "paragraph": _enclosing_paragraph(paras, line),
                    "path": path,
                    "line": line,
                    "anchor": f"{path}:{line}",
                }
            )
        for fop in _dicts(analysis.get("fileOps")):
            line = int(fop.get("line") or 0)
            fname = str(fop.get("fileName") or "").upper()
            file_ops.append(
                {
                    "operation": str(fop.get("op") or ""),
                    "fileName": fname,
                    "dd": assign_dd.get(fname, ""),
                    "paragraph": _enclosing_paragraph(paras, line),
                    "path": path,
                    "line": line,
                    "anchor": f"{path}:{line}",
                }
            )
        for call in _dicts(analysis.get("calls")):
            line = int(call.get("line") or 0)
            ext_calls.append(
                {
                    "target": str(call.get("target") or ""),
                    "kind": str(call.get("kind") or "CALL"),
                    "paragraph": _enclosing_paragraph(paras, line),
                    "path": path,
                    "line": line,
                    "anchor": f"{path}:{line}",
                }
            )
        for dyn in _dicts(analysis.get("dynamics")):
            line = int(dyn.get("line") or 0)
            dynamics.append(
                {
                    "badge": DYNAMIC_BADGE,
                    "kind": str(dyn.get("kind") or ""),
                    "target": str(dyn.get("target") or ""),
                    "detail": str(dyn.get("detail") or ""),
                    "paragraph": _enclosing_paragraph(paras, line) if paras else "",
                    "path": path,
                    "line": line,
                    "anchor": f"{path}:{line}",
                }
            )
    return {
        "errorCodes": error_codes,
        "sqlOperations": sql_ops,
        "fileOperations": file_ops,
        "externalCalls": ext_calls,
        "dynamicCaveats": dynamics,
    }


# ---- Verification Matrix (.cut stdlib parser) ----


def _first_group(match: re.Match[str]) -> str:
    return next((str(grp).strip() for grp in match.groups() if grp), "")


def _parse_cut_file(repo: Path, cut_path: Path) -> dict[str, Any] | None:
    try:
        raw = cut_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        logger.debug("skipping unreadable .cut file %s", cut_path, exc_info=True)
        return None
    rel = cut_path.relative_to(repo).as_posix()
    stem_target = cut_path.name.split(".", 1)[0].upper()
    suite_name = stem_target
    explicit_program = ""
    real_calls: set[str] = set()
    shared_mocks: set[tuple[str, str]] = set()
    tests: list[dict[str, Any]] = []
    cur_test: dict[str, Any] | None = None

    for lineno, line in enumerate(split_source_lines(raw), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("*>"):
            continue
        m_suite = _CUT_SUITE_RE.match(stripped)
        if m_suite:
            suite_name = _first_group(m_suite) or suite_name
            continue
        m_prog = _CUT_PROG_RE.match(stripped)
        if m_prog:
            explicit_program = _first_group(m_prog).upper()
            continue
        m_real = _CUT_REAL_CALL_RE.match(stripped)
        if m_real:
            real_calls.add(m_real.group(1).upper())
            continue
        m_case = _CUT_CASE_RE.match(stripped)
        if m_case:
            cur_test = {
                "name": _first_group(m_case),
                "line": lineno,
                "mocks": set(),
                "expects": set(),
                "tokens": set(_TOKEN_RE.findall(stripped.upper())),
                "rawText": stripped.upper(),
            }
            tests.append(cur_test)
            continue
        _record_cut_body_line(stripped, cur_test, shared_mocks)

    return {
        "name": suite_name,
        "path": rel,
        "targetProgram": explicit_program or stem_target,
        "realCalls": sorted(real_calls),
        "sharedMocks": shared_mocks,
        "tests": tests,
    }


def _record_cut_body_line(
    stripped: str,
    cur_test: dict[str, Any] | None,
    shared_mocks: set[tuple[str, str]],
) -> None:
    m_mock = _CUT_MOCK_RE.match(stripped)
    if m_mock:
        kind = m_mock.group(1).upper()
        tgt = (m_mock.group(2) or m_mock.group(3) or m_mock.group(4) or "").upper()
        pair = (kind, tgt)
        if cur_test is None:
            shared_mocks.add(pair)
        else:
            cur_test["mocks"].add(pair)
    if cur_test is None:
        return
    m_exp = _CUT_EXPECT_RE.match(stripped)
    if m_exp:
        cur_test["expects"].add(m_exp.group(1).upper())
    cur_test["tokens"].update(t.upper() for t in _TOKEN_RE.findall(stripped))
    cur_test["rawText"] = f"{cur_test['rawText']} {stripped.upper()}"


def _program_boundaries(side_effects: dict[str, Any]) -> list[dict[str, str]]:
    boundaries: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _add(kind: str, target: str) -> None:
        key = (kind, target.upper())
        if target and key not in seen:
            seen.add(key)
            boundaries.append({"kind": kind, "target": target.upper()})

    for call in side_effects["externalCalls"]:
        kind = "CICS" if str(call["kind"]).startswith("CICS") else "CALL"
        _add(kind, str(call["target"]))
    for sql in side_effects["sqlOperations"]:
        _add("SQL", f"{sql['operation']} {sql['table']}")
    for fop in side_effects["fileOperations"]:
        if str(fop["operation"]).upper() != "OPEN":
            _add("FILE", f"{fop['operation']} {fop['fileName']}")
    for dyn in side_effects["dynamicCaveats"]:
        if dyn["kind"] == "mq":
            _add("MQ", str(dyn["target"]))
    return boundaries


def _boundary_covered_by(
    boundary: dict[str, str], suites: list[dict[str, Any]]
) -> list[str]:
    b_kind = boundary["kind"]
    b_target = boundary["target"]
    b_parts = b_target.split()
    matched: list[str] = []
    for suite in suites:
        all_mocks: set[tuple[str, str]] = set(suite["sharedMocks"])
        for t in suite["tests"]:
            all_mocks.update(t["mocks"])
        if _mocks_cover_boundary(b_kind, b_target, b_parts, all_mocks):
            matched.append(str(suite["path"]))
    return matched


def _mocks_cover_boundary(
    b_kind: str,
    b_target: str,
    b_parts: list[str],
    mocks: set[tuple[str, str]],
) -> bool:
    for m_kind, m_tgt in mocks:
        if b_kind == "CALL" and m_kind == "CALL" and m_tgt == b_target:
            return True
        if b_kind == "MQ" and m_kind == "MQ" and m_tgt == b_target:
            return True
        if b_kind == "CICS" and m_kind == "CICS":
            return True
        if b_kind == "SQL" and m_kind == "SQL":
            if not m_tgt or m_tgt in b_parts:
                return True
        if b_kind == "FILE" and m_kind in ("READ", "WRITE", "REWRITE", "DELETE"):
            if len(b_parts) >= 2 and m_kind == b_parts[0] and m_tgt == b_parts[1]:
                return True
    return False


def _rule_keywords(text: str, extra: str = "") -> set[str]:
    tokens = {t.upper() for t in _TOKEN_RE.findall(f"{text} {extra}")}
    return {t for t in tokens if t not in _STOP_TOKENS}


def _match_tests_for_rule(
    keywords: set[str], code_lit: str, suites: list[dict[str, Any]]
) -> list[str]:
    hits: list[str] = []
    lit_up = code_lit.upper()
    for suite in suites:
        for t in suite["tests"]:
            matched = bool(lit_up and lit_up in t["rawText"]) or bool(
                keywords and (keywords & (t["expects"] | t["tokens"]))
            )
            if matched:
                hits.append(f"{suite['path']}:{t['name']}")
    return hits


def _build_verification_matrix(
    repo: Path,
    resolved: _ResolvedTarget,
    rules: dict[str, Any],
    side_effects: dict[str, Any],
) -> dict[str, Any]:
    target_progs = {PurePosixPath(p).stem.upper() for p in resolved.program_paths if p}
    if resolved.kind == "program":
        target_progs.add(resolved.target.upper())
    matched_suites: list[dict[str, Any]] = []
    for cut_path in scan_api.find_suites(repo):
        parsed = _parse_cut_file(repo, cut_path)
        if parsed is None:
            continue
        suite_targets = {parsed["targetProgram"], *parsed["realCalls"]}
        if suite_targets & target_progs:
            matched_suites.append(parsed)

    boundaries = _program_boundaries(side_effects)
    covered: list[dict[str, Any]] = []
    uncovered: list[dict[str, Any]] = []
    for b in boundaries:
        suites_covering = _boundary_covered_by(b, matched_suites)
        if suites_covering:
            covered.append({**b, "suites": suites_covering})
        else:
            uncovered.append(b)

    rule_coverage: list[dict[str, Any]] = []
    for r in rules["validations"] + rules["calculations"]:
        kws = _rule_keywords(str(r["text"]), str(r["paragraph"]))
        tests_hit = _match_tests_for_rule(kws, "", matched_suites)
        rule_coverage.append(
            {
                "id": r["id"],
                "kind": r["tag"],
                "text": r["text"],
                "anchor": r["anchor"],
                "covered": bool(tests_hit),
                "tests": tests_hit,
            }
        )
    for err in side_effects["errorCodes"]:
        kws = _rule_keywords(str(err["target"]), str(err["paragraph"]))
        tests_hit = _match_tests_for_rule(kws, str(err["code"]), matched_suites)
        rule_coverage.append(
            {
                "id": f"ERR-{err['code']}",
                "kind": "ERROR",
                "text": f"{err['target']} = {err['code']}",
                "anchor": err["anchor"],
                "covered": bool(tests_hit),
                "tests": tests_hit,
            }
        )

    serialized_suites = [
        {
            "name": s["name"],
            "path": s["path"],
            "targetProgram": s["targetProgram"],
            "testCount": len(s["tests"]),
            "tests": [{"name": t["name"], "line": t["line"]} for t in s["tests"]],
        }
        for s in matched_suites
    ]
    total_tests = sum(s["testCount"] for s in serialized_suites)
    return {
        "testSuites": serialized_suites,
        "testCount": total_tests,
        "coveredBoundaries": covered,
        "uncoveredBoundaries": uncovered,
        "ruleCoverage": rule_coverage,
        "summary": {
            "suites": len(serialized_suites),
            "tests": total_tests,
            "boundariesCovered": len(covered),
            "boundariesTotal": len(boundaries),
            "rulesCovered": sum(1 for rc in rule_coverage if rc["covered"]),
            "rulesTotal": len(rule_coverage),
        },
    }


# ---- Top-level orchestrator ----


def _read_target_sources(
    repo: Path,
    resolved: _ResolvedTarget,
    by_path: dict[str, dict[str, Any]],
) -> tuple[dict[str, list[str]], dict[str, dict[str, Any]]]:
    source_lines: dict[str, list[str]] = {}
    analyses: dict[str, dict[str, Any]] = {}
    for path in resolved.all_paths:
        if not path:
            continue
        try:
            _rel, lines, _enc = source.read_source_lines(repo, path)
        except (source.SourceError, OSError):
            logger.debug("could not read source %s", path, exc_info=True)
            continue
        source_lines[path] = lines
        lang = str(by_path.get(path, {}).get("l") or "")
        if not lang:
            lang = "JCL" if path.lower().endswith((".jcl", ".cntl")) else "COBOL"
        analyses[path] = source.extract_analysis(lines, lang)
    return source_lines, analyses


def generate_spec(
    repo: Path | str,
    target: str,
    *,
    graph: dict[str, Any] | None = None,
    db: Path | str | None = None,
) -> dict[str, Any]:
    """Generate a living functional specification for a program, CICS transaction, or JCL job."""
    repo_path = Path(repo).resolve()
    if not repo_path.is_dir():
        raise SpecError(f"Repository path is not a directory: {repo}")
    built_graph = _load_graph(repo_path, graph=graph, db=db)
    by_path, _files = _index_files(built_graph)
    resolved = _resolve_target(repo_path, built_graph, target)
    source_lines, analyses = _read_target_sources(repo_path, resolved, by_path)

    overview = _build_overview(repo_path, built_graph, resolved, by_path, analyses)
    inputs_outputs = _build_inputs_outputs(
        repo_path,
        built_graph,
        resolved,
        analyses,
        overview["entryPoints"]["screens"],
    )
    rules = _build_rules(built_graph, resolved.program_paths, source_lines)
    decision_tables: list[dict[str, Any]] = []
    for path in resolved.program_paths:
        if path in source_lines:
            decision_tables.extend(extract_decision_tables(source_lines[path], path))
    side_effects = _build_error_codes_and_side_effects(resolved, source_lines, analyses)
    verification = _build_verification_matrix(repo_path, resolved, rules, side_effects)

    return {
        "schema": SPEC_SCHEMA,
        "overview": overview,
        "inputsOutputs": inputs_outputs,
        "rules": rules,
        "decisionTables": decision_tables,
        "errorCodesAndSideEffects": side_effects,
        "verificationMatrix": verification,
    }


# ---- Formatters ----


def _md_cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def _md_data_section(title: str, items: list[dict[str, Any]]) -> list[str]:
    if not items:
        return []
    lines = [
        f"### {title}",
        "",
        "| Field | Level | PIC / Usage | 88-Level Values | Origin |",
        "|---|---|---|---|---|",
    ]
    for item in items:
        pic = " ".join(p for p in (item["pic"], item["usage"]) if p) or "GROUP"
        conds = ", ".join(
            f"`{c['name']}` ({c['value']})" if c["value"] else f"`{c['name']}`"
            for c in item["conditions"]
        )
        origin = (
            f"COPY `{item['copybook']}` (`{item['anchor']}`)"
            if item["fromCopybook"]
            else f"`{item['anchor']}`"
        )
        lines.append(
            f"| `{_md_cell(item['name'])}` | {item['level']} | `{_md_cell(pic)}` "
            f"| {_md_cell(conds or '—')} | {_md_cell(origin)} |"
        )
    lines.append("")
    return lines


def _md_overview(ov: dict[str, Any]) -> list[str]:
    lines = [
        f"# Functional Specification: {ov['target']}",
        "",
        "## Overview & Entry Points",
        "",
        "| Attribute | Value |",
        "|---|---|",
        f"| Target | `{_md_cell(ov['target'])}` ({_md_cell(ov['kind'])}) |",
        f"| Path(s) | {', '.join(f'`{p}`' for p in ov['paths']) or '—'} |",
        f"| Language | {_md_cell(ov['language'])} |",
        f"| Lines of Code | {ov['loc']} |",
        f"| Summary | {_md_cell(ov['summary'])} |",
        "",
    ]
    ep = ov["entryPoints"]
    if ep["callers"]:
        lines.append("### Callers")
        lines.extend(
            f"- `{c['name']}` ({c['kind']}) — `{c['path']}`" for c in ep["callers"]
        )
        lines.append("")
    if ep["transactions"]:
        lines.append("### CICS Transactions")
        lines.extend(
            f"- `{t['id']}` — {t['name']} -> `{t['program']}`"
            + (f" (`{t['definition']}`)" if t["definition"] else "")
            for t in ep["transactions"]
        )
        lines.append("")
    if ep["screens"]:
        lines.append("### Screens / BMS Maps")
        lines.extend(
            f"- `{s['name']}` — `{s['path']}`"
            + (f" ({s['title']})" if s.get("title") else "")
            for s in ep["screens"]
        )
        lines.append("")
    if ep["batchSteps"]:
        lines.append("### Batch Steps")
        lines.extend(
            f"- Job `{b['job']}`"
            + (f" step `{b['step']}`" if b.get("step") else "")
            + (f" -> `{b['program']}`" if b.get("program") else "")
            + (f" (datasets: {', '.join(b['datasets'])})" if b.get("datasets") else "")
            for b in ep["batchSteps"]
        )
        lines.append("")
    return lines


def _md_inputs_outputs(io: dict[str, Any]) -> list[str]:
    lines = ["## Inputs & Outputs", ""]
    ds = io["dataStructures"]
    lines.extend(_md_data_section("LINKAGE SECTION", ds["linkage"]))
    lines.extend(_md_data_section("FILE SECTION", ds["file"]))
    lines.extend(_md_data_section("WORKING-STORAGE SECTION", ds["workingStorage"]))
    if io["db2Tables"]:
        lines.extend(
            [
                "### DB2 Tables",
                "",
                "| Table | CRUD | Operations |",
                "|---|---|---|",
            ]
        )
        for tbl in io["db2Tables"]:
            ops = ", ".join(tbl["operations"]) or "—"
            lines.append(
                f"| `{_md_cell(tbl['name'])}` | `{tbl['access'] or '—'}` | {_md_cell(ops)} |"
            )
        lines.append("")
    if io["datasets"]:
        lines.extend(
            [
                "### Datasets & Files",
                "",
                "| Dataset / DD | File Name | CRUD | Operations |",
                "|---|---|---|---|",
            ]
        )
        for d in io["datasets"]:
            ops = ", ".join(d["operations"]) or "—"
            lines.append(
                f"| `{_md_cell(d['name'])}` | `{_md_cell(d.get('fileName') or '—')}` "
                f"| `{d['access'] or '—'}` | {_md_cell(ops)} |"
            )
        lines.append("")
    if len(lines) == 2:
        lines.extend(["_No structured inputs or outputs detected._", ""])
    return lines


def _md_rules(rules: dict[str, Any]) -> list[str]:
    lines = ["## Business Rules", ""]
    if rules["validations"]:
        lines.extend(
            [
                "### Validation Rules (`CHECK`)",
                "",
                "| ID | Rule | Paragraph | Source Anchor |",
                "|---|---|---|---|",
            ]
        )
        for r in rules["validations"]:
            lines.append(
                f"| `{r['id']}` | {_md_cell(r['text'])} | `{_md_cell(r['paragraph'] or '—')}` "
                f"| `{_md_cell(r['anchor'])}` |"
            )
        lines.append("")
    if rules["calculations"]:
        lines.extend(
            [
                "### Calculation Formulas (`CALC`)",
                "",
                "| ID | Formula | Paragraph | Source Anchor |",
                "|---|---|---|---|",
            ]
        )
        for r in rules["calculations"]:
            lines.append(
                f"| `{r['id']}` | {_md_cell(r['text'])} | `{_md_cell(r['paragraph'] or '—')}` "
                f"| `{_md_cell(r['anchor'])}` |"
            )
        lines.append("")
    if not rules["validations"] and not rules["calculations"]:
        lines.extend(["_No validation or calculation rules extracted._", ""])
    return lines


def _md_decision_tables(tables: list[dict[str, Any]]) -> list[str]:
    lines = ["## Decision Tables", ""]
    if not tables:
        lines.extend(["_No decision tables extracted._", ""])
        return lines
    for idx, tbl in enumerate(tables, 1):
        lines.extend(
            [
                f"### Table {idx}: `{tbl['subject']}` (`{tbl['paragraph']}`, `{tbl['anchor']}`)",
                "",
                "| Condition | Outcome / Actions | Line |",
                "|---|---|---|",
            ]
        )
        for row in tbl["rows"]:
            actions = "; ".join(f"`{a}`" for a in row["actions"])
            lines.append(
                f"| `{_md_cell(row['condition'])}` | {_md_cell(actions)} | {row['line']} |"
            )
        lines.append("")
    return lines


def _md_side_effects(se: dict[str, Any]) -> list[str]:
    lines = ["## Error Codes & Side Effects", ""]
    if se["errorCodes"]:
        lines.extend(
            [
                "### Error & Status Codes",
                "",
                "| Code | Target Field | Paragraph | Anchor |",
                "|---|---|---|---|",
            ]
        )
        for err in se["errorCodes"]:
            lines.append(
                f"| `{_md_cell(err['code'])}` | `{_md_cell(err['target'])}` "
                f"| `{_md_cell(err['paragraph'])}` | `{_md_cell(err['anchor'])}` |"
            )
        lines.append("")
    if se["sqlOperations"]:
        lines.extend(
            [
                "### EXEC SQL Operations",
                "",
                "| Operation | Table | Paragraph | Anchor |",
                "|---|---|---|---|",
            ]
        )
        for sql in se["sqlOperations"]:
            lines.append(
                f"| `{sql['operation']}` | `{_md_cell(sql['table'])}` "
                f"| `{_md_cell(sql['paragraph'])}` | `{_md_cell(sql['anchor'])}` |"
            )
        lines.append("")
    if se["fileOperations"]:
        lines.extend(
            [
                "### File I/O Operations",
                "",
                "| Operation | File | DD | Paragraph | Anchor |",
                "|---|---|---|---|---|",
            ]
        )
        for fop in se["fileOperations"]:
            lines.append(
                f"| `{fop['operation']}` | `{_md_cell(fop['fileName'])}` "
                f"| `{_md_cell(fop['dd'] or '—')}` | `{_md_cell(fop['paragraph'])}` "
                f"| `{_md_cell(fop['anchor'])}` |"
            )
        lines.append("")
    if se["externalCalls"]:
        lines.extend(["### External Calls", ""])
        lines.extend(
            f"- `{c['kind']}` `{c['target']}` in `{c['paragraph']}` (`{c['anchor']}`)"
            for c in se["externalCalls"]
        )
        lines.append("")
    if se["dynamicCaveats"]:
        lines.extend([f"### {DYNAMIC_BADGE} Caveats", ""])
        lines.extend(
            f"- **{d['badge']}** `{d['kind']}` -> `{d['target']}`: {d['detail']} (`{d['anchor']}`)"
            for d in se["dynamicCaveats"]
        )
        lines.append("")
    if len(lines) == 2:
        lines.extend(["_No error codes or external side effects detected._", ""])
    return lines


def _md_verification(vm: dict[str, Any]) -> list[str]:
    summary = vm["summary"]
    lines = [
        "## Verification Matrix",
        "",
        f"- **Test Suites**: {summary['suites']} (`{summary['tests']}` test cases)",
        f"- **Boundary Coverage**: {summary['boundariesCovered']}/{summary['boundariesTotal']}",
        f"- **Rule / Error Coverage**: {summary['rulesCovered']}/{summary['rulesTotal']}",
        "",
    ]
    if vm["testSuites"]:
        lines.extend(["### Executable `.cut` Suites", ""])
        for suite in vm["testSuites"]:
            lines.append(
                f"- `{suite['path']}` — **{suite['name']}** ({suite['testCount']} tests)"
            )
        lines.append("")
    if vm["coveredBoundaries"] or vm["uncoveredBoundaries"]:
        lines.extend(
            [
                "### Boundary Verification",
                "",
                "| Boundary | Kind | Status | Suites |",
                "|---|---|---|---|",
            ]
        )
        for b in vm["coveredBoundaries"]:
            lines.append(
                f"| `{_md_cell(b['target'])}` | `{b['kind']}` | Covered "
                f"| {_md_cell(', '.join(b['suites']))} |"
            )
        for b in vm["uncoveredBoundaries"]:
            lines.append(
                f"| `{_md_cell(b['target'])}` | `{b['kind']}` | Uncovered | — |"
            )
        lines.append("")
    if vm["ruleCoverage"]:
        lines.extend(
            [
                "### Rule Coverage",
                "",
                "| ID | Kind | Rule | Status | Anchor |",
                "|---|---|---|---|---|",
            ]
        )
        for rc in vm["ruleCoverage"]:
            status = "Covered" if rc["covered"] else "Uncovered"
            lines.append(
                f"| `{rc['id']}` | `{rc['kind']}` | {_md_cell(rc['text'])} "
                f"| {status} | `{_md_cell(rc['anchor'])}` |"
            )
        lines.append("")
    return lines


def format_markdown(spec: dict[str, Any]) -> str:
    """Render a specification dictionary as clean Markdown."""
    sections = [
        *_md_overview(spec["overview"]),
        *_md_inputs_outputs(spec["inputsOutputs"]),
        *_md_rules(spec["rules"]),
        *_md_decision_tables(spec["decisionTables"]),
        *_md_side_effects(spec["errorCodesAndSideEffects"]),
        *_md_verification(spec["verificationMatrix"]),
    ]
    return "\n".join(sections).rstrip() + "\n"


def format_text(spec: dict[str, Any]) -> str:
    """Render a specification dictionary as plain terminal text."""
    ov = spec["overview"]
    rules = spec["rules"]
    tables = spec["decisionTables"]
    se = spec["errorCodesAndSideEffects"]
    vm = spec["verificationMatrix"]
    summary = vm["summary"]
    lines = [
        f"FUNCTIONAL SPECIFICATION: {ov['target']} ({ov['kind']})",
        f"Paths: {', '.join(ov['paths']) or '-'} | Language: {ov['language']} | LOC: {ov['loc']}",
        f"Summary: {ov['summary']}",
        "",
        f"VALIDATION RULES (CHECK): {len(rules['validations'])}",
    ]
    lines.extend(
        f"  [{r['id']}] {r['text']} ({r['paragraph']} @ {r['anchor']})"
        for r in rules["validations"]
    )
    lines.append(f"CALCULATION FORMULAS (CALC): {len(rules['calculations'])}")
    lines.extend(
        f"  [{r['id']}] {r['text']} ({r['paragraph']} @ {r['anchor']})"
        for r in rules["calculations"]
    )
    lines.append(f"DECISION TABLES: {len(tables)}")
    for tbl in tables:
        lines.append(f"  * {tbl['subject']} ({tbl['paragraph']} @ {tbl['anchor']})")
        for row in tbl["rows"]:
            lines.append(
                f"      WHEN {row['condition']} => {'; '.join(row['actions'])} [L{row['line']}]"
            )
    lines.append(f"ERROR CODES: {len(se['errorCodes'])}")
    lines.extend(
        f"  - {e['code']} -> {e['target']} ({e['anchor']})" for e in se["errorCodes"]
    )
    if se["dynamicCaveats"]:
        lines.append(f"CAVEATS ({DYNAMIC_BADGE}):")
        lines.extend(
            f"  - {d['badge']} {d['kind']} {d['target']}: {d['detail']} ({d['anchor']})"
            for d in se["dynamicCaveats"]
        )
    lines.extend(
        [
            "",
            f"VERIFICATION: {summary['suites']} suite(s), {summary['tests']} test(s), "
            f"boundaries {summary['boundariesCovered']}/{summary['boundariesTotal']}, "
            f"rules {summary['rulesCovered']}/{summary['rulesTotal']}",
        ]
    )
    return "\n".join(lines).rstrip() + "\n"


def format_json(spec: dict[str, Any]) -> str:
    """Render a specification dictionary as pretty-printed JSON."""
    return json.dumps(spec, indent=2) + "\n"
