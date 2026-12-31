"""PR Change-Risk & Affected-Test Analyzer.

Given a repository and either a git revision range (``base`` / ``head``) or an
explicit list of changed files, this module computes:

1. **Blast radius** across the workspace graph (programs, copybooks, CICS
   transactions, batch jobs/PROCs, screens, DB2 tables, and datasets).
2. **COBOL business-rule diff** (added, removed, modified rules) comparing
   baseline source from ``git show <base>:<path>`` against the current file on
   disk.
3. **Mock coverage** by matching affected programs to ``.cut`` mock suites and
   optionally executing those suites via a safe ``lu mock run`` subprocess
   (never importing ``lucille.mock``, respecting ``.importlinter``).
4. **Deterministic risk level** (``LOW`` | ``MEDIUM`` | ``HIGH`` | ``CRITICAL``)
   with human-readable reasons and text / Markdown / JSON formatters.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import subprocess
import tempfile
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from lucille.cobol import api as cobol_api
from lucille.core.lines import split_source_lines
from lucille.core.paths import find_executable, is_within_directory
from lucille.scan import api as scan_api
from lucille.workspace.floorplan.agents import lucille_command
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.impact import impact_of
from lucille.workspace.floorplan.scan_data import ScanData, ScanDataError, load_scan

logger = logging.getLogger(__name__)

#: Ordered risk levels from lowest to highest severity.
RISK_LEVELS: tuple[str, ...] = ("LOW", "MEDIUM", "HIGH", "CRITICAL")

_RISK_RANK: dict[str, int] = {level: idx for idx, level in enumerate(RISK_LEVELS)}

#: Maximum length of a git revision reference accepted from CLI/API callers.
MAX_GIT_REF_CHARS = 200
_GIT_REF_RE = re.compile(r"^[A-Za-z0-9._/~^-]+$")
_GIT_TIMEOUT_S = 30
_MOCK_TIMEOUT_S = 300

_PROGRAM_SUFFIXES = frozenset(
    (*cobol_api.SOURCE_SUFFIXES, ".pli", ".pl1", ".asm", ".hlasm")
)
_COBOL_PROGRAM_SUFFIXES = frozenset(cobol_api.SOURCE_SUFFIXES)
_COPYBOOK_SUFFIXES = frozenset((*cobol_api.COPYBOOK_SUFFIXES, ".inc"))
_JOB_SUFFIXES = frozenset({".jcl", ".prc", ".proc"})
_SCREEN_SUFFIXES = frozenset({".bms", ".mfs"})

_CUT_PROGRAM_RE = re.compile(r"^\s*PROGRAM\s+[\"']?([^\s\"']+)[\"']?", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]+")
_DB2_KINDS = frozenset({"table", "db2", "db2_table", "view", "alias"})

_COPYBOOK_WRAPPER_HEADER = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. CPYWRAP.\n"
    "       PROCEDURE DIVISION.\n"
    "       COPYBOOK-BODY.\n"
)
_COPYBOOK_WRAPPER_LINES = 4


class PrImpactError(Exception):
    """Raised when PR impact inputs or git resolution cannot proceed."""


@dataclass(frozen=True)
class _ExtractedRule:
    file: str
    kind: str
    paragraph: str
    line: int | None
    text: str
    lhs: str
    inputs: frozenset[str]
    tokens: frozenset[str]


def risk_rank(level: str) -> int:
    """Numeric rank of *level* (0=LOW .. 3=CRITICAL)."""
    upper = level.upper()
    if upper not in _RISK_RANK:
        raise ValueError(f"unknown risk level: {level!r}")
    return _RISK_RANK[upper]


# ---------------------------------------------------------------------------
# Safe git execution & changed-file resolution
# ---------------------------------------------------------------------------


def validate_git_ref(ref: str, *, label: str = "ref") -> str:
    """Validate a git revision string before passing it to ``git``.

    Rejects empty strings, leading ``-`` (option injection), ``..`` range
    smuggling, control characters, and characters outside the safe ref set.
    """
    if (
        not isinstance(ref, str)
        or not ref
        or len(ref) > MAX_GIT_REF_CHARS
        or ref.startswith("-")
        or ref.startswith("/")
        or ref.endswith("/")
        or ".." in ref
        or not _GIT_REF_RE.fullmatch(ref)
    ):
        raise PrImpactError(f"invalid git {label}: {ref!r}")
    return ref


def _run_git(
    repo: Path, args: list[str], *, timeout: int = _GIT_TIMEOUT_S
) -> subprocess.CompletedProcess[str]:
    git_bin = find_executable("git", exclude=[repo])
    if git_bin is None:
        raise PrImpactError("git is not installed or not on PATH")
    try:
        return subprocess.run(
            [git_bin, "-c", "core.fsmonitor=false", *args],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.debug("git command failed: %s", args, exc_info=True)
        raise PrImpactError(f"git command failed: {exc}") from exc


def _normalize_rel_path(repo: Path, raw: str) -> str | None:
    cleaned = raw.strip().replace("\\", "/")
    if not cleaned:
        return None
    candidate = Path(cleaned)
    if candidate.is_absolute():
        if not is_within_directory(candidate, repo):
            raise PrImpactError(f"file path escapes repository: {raw!r}")
        cleaned = candidate.resolve().relative_to(repo.resolve()).as_posix()
    else:
        pure = PurePosixPath(cleaned)
        parts = [p for p in pure.parts if p not in ("", ".")]
        if not parts or ".." in parts:
            raise PrImpactError(f"invalid relative file path: {raw!r}")
        cleaned = "/".join(parts)
    return cleaned


def _git_changed_files(repo: Path, base: str, head: str | None) -> list[str]:
    validate_git_ref(base, label="base")
    found: set[str] = set()
    if head is not None:
        validate_git_ref(head, label="head")
        proc = _run_git(repo, ["diff", "--name-only", f"{base}...{head}"])
        if proc.returncode != 0:
            proc = _run_git(repo, ["diff", "--name-only", base, head])
        if proc.returncode != 0:
            detail = proc.stderr.strip() or f"exit {proc.returncode}"
            raise PrImpactError(f"git diff {base}...{head} failed: {detail}")
        found.update(split_source_lines(proc.stdout))
    else:
        proc = _run_git(repo, ["diff", "--name-only", base])
        if proc.returncode != 0:
            detail = proc.stderr.strip() or f"exit {proc.returncode}"
            raise PrImpactError(f"git diff {base} failed: {detail}")
        found.update(split_source_lines(proc.stdout))
        untracked = _run_git(repo, ["ls-files", "--others", "--exclude-standard"])
        if untracked.returncode == 0:
            found.update(split_source_lines(untracked.stdout))
    normalized = [
        rel for item in found if (rel := _normalize_rel_path(repo, item)) is not None
    ]
    return sorted(set(normalized))


def _resolve_changed_files(
    repo: Path,
    *,
    base: str,
    head: str | None,
    files: Sequence[str] | None,
) -> list[str]:
    if files is not None:
        normalized = [
            rel
            for item in files
            if (rel := _normalize_rel_path(repo, item)) is not None
        ]
        return sorted(set(normalized))
    return _git_changed_files(repo, base, head)


def _has_git_dir(repo: Path) -> bool:
    resolved = repo.resolve()
    return any(
        (candidate / ".git").exists() for candidate in (resolved, *resolved.parents)
    )


def _git_show_file(repo: Path, ref: str, rel_path: str) -> str | None:
    if (
        rel_path.startswith("-")
        or ".." in PurePosixPath(rel_path).parts
        or not _has_git_dir(repo)
    ):
        return None
    try:
        validate_git_ref(ref, label="base")
        proc = _run_git(repo, ["show", f"{ref}:{rel_path}"])
    except PrImpactError:
        logger.debug("git show unavailable for %s:%s", ref, rel_path, exc_info=True)
        return None
    return proc.stdout if proc.returncode == 0 else None


# ---------------------------------------------------------------------------
# Workspace graph & blast radius
# ---------------------------------------------------------------------------


def _load_temp_scan(db_path: Path) -> ScanData:
    """Load a temporary scan DB via ``floorplan.scan_data.load_scan``."""
    return load_scan(db_path)


def _build_workspace_graph(repo: Path) -> dict[str, Any]:
    """Scan *repo* into a temporary SQLite DB and build its floorplan graph."""
    try:
        with tempfile.TemporaryDirectory(prefix="lucille-pr-impact-") as tmpdir:
            db_path = Path(tmpdir) / "scan.db"
            scan_api.scan_repository(
                repo, db_path, incremental=False, jobs=1, store_results=False
            )
            scan = _load_temp_scan(db_path)
            return build_graph(scan, repo, datasets=False)
    except (ScanDataError, OSError, RuntimeError, sqlite3.Error):
        logger.debug("floorplan graph build failed for %s", repo, exc_info=True)
        return {}


def _fallback_kind(rel_path: str) -> str:
    suffix = PurePosixPath(rel_path).suffix.lower()
    if suffix in _PROGRAM_SUFFIXES:
        return "program"
    if suffix in _COPYBOOK_SUFFIXES:
        return "copybook"
    if suffix in _JOB_SUFFIXES:
        return "job"
    if suffix in _SCREEN_SUFFIXES:
        return "bms"
    return ""


def _record_store(
    name: str, kind: str, db2_tables: set[str], datasets: set[str]
) -> None:
    if not name:
        return
    if kind.lower() in _DB2_KINDS:
        db2_tables.add(name)
    else:
        datasets.add(name)


def _collect_impact_groups(
    impact: dict[str, Any],
    file_kinds: dict[str, str],
    *,
    programs: set[str],
    copybooks: set[str],
    transactions: set[str],
    batch_jobs: set[str],
    db2_tables: set[str],
    datasets: set[str],
) -> None:
    for group in impact.get("groups", []):
        key = group.get("key")
        for item in group.get("items", []):
            ref = str(item.get("ref") or "")
            name = str(item.get("name") or "")
            note = str(item.get("note") or "")
            if key == "transactions":
                transactions.add(name or ref)
            elif key == "changes":
                _record_store(name, note, db2_tables, datasets)
            elif ref.startswith("f:"):
                path = ref[2:]
                kind = file_kinds.get(path) or note or _fallback_kind(path)
                _add_member_by_kind(
                    path,
                    kind,
                    programs=programs,
                    copybooks=copybooks,
                    batch_jobs=batch_jobs,
                )


def _add_member_by_kind(
    path: str,
    kind: str,
    *,
    programs: set[str],
    copybooks: set[str],
    batch_jobs: set[str],
) -> None:
    if kind == "program":
        programs.add(path)
    elif kind == "copybook":
        copybooks.add(path)
    elif kind in ("job", "proc"):
        batch_jobs.add(path)


def _collect_routes_and_flows(
    graph: dict[str, Any],
    programs: set[str],
    batch_jobs: set[str],
    transactions: set[str],
) -> None:
    for route in graph.get("routes", []):
        if route.get("f") in programs:
            label = f"{route.get('m', 'TRAN')} {route.get('p', '')}".strip()
            if label:
                transactions.add(label)
    affected_refs = {f"f:{p}" for p in programs | batch_jobs}
    for flow in (*graph.get("flows", []), *graph.get("more_flows", [])):
        about = str(flow.get("about") or "")
        steps = flow.get("steps") or []
        step_refs = {str(s.get("ref") or "") for s in steps if isinstance(s, dict)}
        if about in batch_jobs or (step_refs & affected_refs):
            if about and about in {f.get("p") for f in graph.get("files", [])}:
                file_kind = next(
                    (
                        str(f.get("kind") or "")
                        for f in graph.get("files", [])
                        if f.get("p") == about
                    ),
                    "",
                )
                if file_kind in ("job", "proc"):
                    batch_jobs.add(about)


def _collect_screens(
    graph: dict[str, Any],
    changed: set[str],
    programs: set[str],
    copybooks: set[str],
) -> set[str]:
    screens: set[str] = set()
    affected = changed | programs | copybooks
    for screen in graph.get("screens", []):
        screen_file = str(screen.get("file") or "")
        behind = screen.get("behind") or []
        behind_files = {
            str(b.get("ref", ""))[2:]
            for b in behind
            if isinstance(b, dict) and str(b.get("ref", "")).startswith("f:")
        }
        bms_files = {
            str(m.get("file") or "")
            for m in (screen.get("bms_maps") or [])
            if isinstance(m, dict)
        }
        if (
            screen_file in affected
            or bool(behind_files & affected)
            or bool(bms_files & affected)
        ):
            label = str(
                screen.get("url") or screen.get("name") or screen.get("id") or ""
            )
            if label:
                screens.add(label)
    for path in changed:
        if _fallback_kind(path) == "bms":
            screens.add(PurePosixPath(path).stem.upper())
    return screens


def _collect_stores_from_crud_and_lineage(
    graph: dict[str, Any],
    members: set[str],
    db2_tables: set[str],
    datasets: set[str],
) -> None:
    crud = graph.get("crud") or {}
    crud_members = crud.get("members") or []
    stores = crud.get("stores") or []
    member_indices = {
        idx
        for idx, entry in enumerate(crud_members)
        if isinstance(entry, dict) and str(entry.get("ref") or "")[2:] in members
    }
    touched_names: set[str] = set()
    for cell in crud.get("cells") or []:
        if len(cell) >= 2 and cell[0] in member_indices:
            store_idx = cell[1]
            if isinstance(store_idx, int) and 0 <= store_idx < len(stores):
                store = stores[store_idx]
                name = str(store.get("name") or "")
                kind = str(store.get("kind") or "")
                _record_store(name, kind, db2_tables, datasets)
                if name:
                    touched_names.add(name)
    _extend_stores_from_code(graph, members, db2_tables, datasets)
    _extend_stores_from_lineage(graph, touched_names, db2_tables, datasets)


def _extend_stores_from_code(
    graph: dict[str, Any],
    members: set[str],
    db2_tables: set[str],
    datasets: set[str],
) -> None:
    code = graph.get("code") or {}
    for path in members:
        facts = code.get(path)
        if not isinstance(facts, dict):
            continue
        for entry in facts.get("sql") or []:
            if isinstance(entry, list | tuple) and entry:
                _record_store(str(entry[0]), "table", db2_tables, datasets)
        for entry in facts.get("files") or []:
            if isinstance(entry, list | tuple) and entry:
                _record_store(str(entry[0]), "dataset", db2_tables, datasets)


def _extend_stores_from_lineage(
    graph: dict[str, Any],
    touched_names: set[str],
    db2_tables: set[str],
    datasets: set[str],
) -> None:
    lineage = graph.get("lineage") or {}
    stores = lineage.get("stores") or {}
    if not isinstance(stores, dict):
        return
    for store_name in touched_names:
        info = stores.get(store_name)
        if not isinstance(info, dict):
            continue
        for edge in info.get("downstream") or []:
            if isinstance(edge, dict):
                _record_store(
                    str(edge.get("name") or ""),
                    str(edge.get("kind") or "dataset"),
                    db2_tables,
                    datasets,
                )


def _compute_blast_radius(
    graph: dict[str, Any], changed_files: list[str]
) -> tuple[dict[str, list[str]], int]:
    """Compute blast radius from *changed_files* over *graph*.

    Returns ``(blast_radius_dict, copybook_program_reach)``.
    """
    file_kinds = {
        str(f["p"]): str(f.get("kind") or "")
        for f in graph.get("files", [])
        if isinstance(f, dict) and isinstance(f.get("p"), str)
    }
    programs: set[str] = set()
    copybooks: set[str] = set()
    transactions: set[str] = set()
    batch_jobs: set[str] = set()
    db2_tables: set[str] = set()
    datasets: set[str] = set()
    copybook_programs: set[str] = set()

    for rel in changed_files:
        kind = file_kinds.get(rel) or _fallback_kind(rel)
        _add_member_by_kind(
            rel, kind, programs=programs, copybooks=copybooks, batch_jobs=batch_jobs
        )
        if not graph:
            continue
        result = impact_of(graph, rel)
        if "error" in result:
            continue
        before_progs = set(programs)
        _collect_impact_groups(
            result,
            file_kinds,
            programs=programs,
            copybooks=copybooks,
            transactions=transactions,
            batch_jobs=batch_jobs,
            db2_tables=db2_tables,
            datasets=datasets,
        )
        if kind == "copybook":
            copybook_programs.update(programs - before_progs)

    if graph:
        _collect_routes_and_flows(graph, programs, batch_jobs, transactions)
        screens = _collect_screens(graph, set(changed_files), programs, copybooks)
        _collect_stores_from_crud_and_lineage(
            graph, programs | batch_jobs, db2_tables, datasets
        )
    else:
        screens = {
            PurePosixPath(p).stem.upper()
            for p in changed_files
            if _fallback_kind(p) == "bms"
        }

    blast = {
        "programs": sorted(programs),
        "copybooks": sorted(copybooks),
        "transactions": sorted(transactions),
        "batchJobs": sorted(batch_jobs),
        "screens": sorted(screens),
        "db2Tables": sorted(db2_tables),
        "datasets": sorted(datasets),
    }
    return blast, len(copybook_programs)


# ---------------------------------------------------------------------------
# Business-rule extraction & diffing
# ---------------------------------------------------------------------------


def _repo_copybook_dirs(repo: Path, graph: dict[str, Any]) -> list[str]:
    dirs: dict[str, None] = {}
    for entry in graph.get("files", []):
        if isinstance(entry, dict) and entry.get("kind") == "copybook":
            folder = PurePosixPath(str(entry.get("p") or "")).parent.as_posix()
            resolved = repo / folder if folder and folder != "." else repo
            if resolved.is_dir():
                dirs.setdefault(str(resolved), None)
    dirs.setdefault(str(repo), None)
    return list(dirs)


def _format_rule_text(rule: dict[str, Any]) -> tuple[str, str]:
    """Return ``(normalized_text, lhs_target)`` for one BusinessRuleExtractor rule."""
    kind = str(rule.get("kind") or "")
    formula = str(rule.get("formula") or "").strip()
    condition = str(rule.get("condition") or "").strip()
    if kind == "calculation":
        text = re.sub(r"\s+", " ", formula or condition)
        lhs = text.split("=", 1)[0].strip().upper() if "=" in text else ""
        return text, lhs
    actions: list[str] = []
    for branch in rule.get("branches") or []:
        if not isinstance(branch, dict):
            continue
        for act in branch.get("actions") or []:
            if isinstance(act, dict) and act.get("text"):
                actions.append(re.sub(r"\s+", " ", str(act["text"]).strip()))
    head = re.sub(r"\s+", " ", condition or formula)
    if actions:
        summary = "; ".join(actions[:2])
        text = f"{head} => {summary}" if head else summary
    else:
        text = head
    return text, ""


def _rule_line(rule: dict[str, Any], offset: int) -> int | None:
    origin = rule.get("origin") or {}
    loc = rule.get("location") or {}
    raw = origin.get("line") or loc.get("line")
    if not isinstance(raw, int):
        return None
    adjusted = raw - offset
    return adjusted if adjusted > 0 else raw


def _extract_rules_from_source(
    source_code: str,
    rel_path: str,
    copybook_dirs: list[str],
    *,
    is_copybook: bool,
) -> list[_ExtractedRule]:
    if not source_code.strip():
        return []
    offset = 0
    text_to_parse = source_code
    upper = source_code.upper()
    if (
        is_copybook
        and "IDENTIFICATION DIVISION" not in upper
        and "PROCEDURE DIVISION" not in upper
    ):
        text_to_parse = _COPYBOOK_WRAPPER_HEADER + source_code
        offset = _COPYBOOK_WRAPPER_LINES
    try:
        parsed = cobol_api.parse_cobol_with_expansion(
            text_to_parse,
            filename=rel_path,
            copybook_paths=copybook_dirs,
            skip_missing_copybooks=True,
            error_recovery=cobol_api.ErrorRecoveryMode.COLLECT_ALL,
        )
        ast = getattr(parsed, "ast", None)
        if ast is None:
            return []
        raw_report = cobol_api.BusinessRuleExtractor().analyze(ast).to_dict()
        stamped = cobol_api.stamp_report_origins(
            raw_report, getattr(parsed, "expansion_source_map", None)
        )
    except Exception:
        logger.debug("business rule extraction failed for %s", rel_path, exc_info=True)
        return []

    extracted: list[_ExtractedRule] = []
    for rule in stamped.get("rules") or []:
        if not isinstance(rule, dict) or rule.get("in_dead_code"):
            continue
        text, lhs = _format_rule_text(rule)
        if not text:
            continue
        kind = str(rule.get("kind") or "decision")
        paragraph = str(rule.get("procedure") or "")
        inputs = frozenset(
            str(item).upper() for item in (rule.get("inputs") or []) if item
        )
        tokens = frozenset(t.upper() for t in _TOKEN_RE.findall(text))
        extracted.append(
            _ExtractedRule(
                file=rel_path,
                kind=kind,
                paragraph=paragraph,
                line=_rule_line(rule, offset),
                text=text,
                lhs=lhs,
                inputs=inputs,
                tokens=tokens,
            )
        )
    return extracted


def _rule_similarity(before: _ExtractedRule, after: _ExtractedRule) -> float:
    if before.kind != after.kind or before.paragraph != after.paragraph:
        return 0.0
    if before.lhs and before.lhs == after.lhs:
        return 1.0
    if before.inputs and after.inputs and not (before.inputs & after.inputs):
        return 0.0
    union = before.tokens | after.tokens
    if not union:
        return 0.0
    jaccard = len(before.tokens & after.tokens) / len(union)
    if (
        before.line is not None
        and after.line is not None
        and abs(before.line - after.line) <= 3
    ):
        jaccard = min(1.0, jaccard + 0.15)
    return jaccard


def _diff_file_rules(
    before_rules: list[_ExtractedRule], after_rules: list[_ExtractedRule]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return ``(added, removed, modified)`` dicts for one file."""
    unmatched_before: list[_ExtractedRule] = []
    after_by_key: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    for idx, rule in enumerate(after_rules):
        after_by_key[(rule.kind, rule.paragraph, rule.text)].append(idx)

    matched_after: set[int] = set()
    for rule in before_rules:
        bucket = after_by_key.get((rule.kind, rule.paragraph, rule.text))
        if bucket:
            matched_after.add(bucket.pop(0))
        else:
            unmatched_before.append(rule)

    unmatched_after = [
        rule for idx, rule in enumerate(after_rules) if idx not in matched_after
    ]
    modified, rem_before, rem_after = _pair_modified_rules(
        unmatched_before, unmatched_after
    )
    added = [_rule_entry(r) for r in rem_after]
    removed = [_rule_entry(r) for r in rem_before]
    return added, removed, modified


def _pair_modified_rules(
    before_list: list[_ExtractedRule], after_list: list[_ExtractedRule]
) -> tuple[list[dict[str, Any]], list[_ExtractedRule], list[_ExtractedRule]]:
    candidates: list[tuple[float, int, int]] = []
    for bi, b_rule in enumerate(before_list):
        for ai, a_rule in enumerate(after_list):
            score = _rule_similarity(b_rule, a_rule)
            if score >= 0.35:
                candidates.append((score, bi, ai))
    candidates.sort(key=lambda item: (-item[0], item[1], item[2]))
    used_b: set[int] = set()
    used_a: set[int] = set()
    modified: list[dict[str, Any]] = []
    for _score, bi, ai in candidates:
        if bi in used_b or ai in used_a:
            continue
        used_b.add(bi)
        used_a.add(ai)
        b_rule = before_list[bi]
        a_rule = after_list[ai]
        modified.append(
            {
                "file": a_rule.file,
                "text": f"{b_rule.text} -> {a_rule.text}",
                "before": b_rule.text,
                "after": a_rule.text,
                "kind": a_rule.kind,
                "paragraph": a_rule.paragraph,
                "line": a_rule.line,
            }
        )
    rem_before = [r for idx, r in enumerate(before_list) if idx not in used_b]
    rem_after = [r for idx, r in enumerate(after_list) if idx not in used_a]
    return modified, rem_before, rem_after


def _rule_entry(rule: _ExtractedRule) -> dict[str, Any]:
    return {
        "file": rule.file,
        "text": rule.text,
        "kind": rule.kind,
        "paragraph": rule.paragraph,
        "line": rule.line,
    }


def _is_cobol_diff_target(rel_path: str, graph: dict[str, Any]) -> tuple[bool, bool]:
    """Return ``(is_cobol, is_copybook)`` for *rel_path*."""
    suffix = PurePosixPath(rel_path).suffix.lower()
    if suffix in _COBOL_PROGRAM_SUFFIXES:
        return True, False
    if suffix in _COPYBOOK_SUFFIXES:
        return True, True
    for entry in graph.get("files", []):
        if isinstance(entry, dict) and entry.get("p") == rel_path:
            if entry.get("l") == "COBOL":
                return True, entry.get("kind") == "copybook"
    return False, False


def _compute_business_rule_diff(
    repo: Path,
    graph: dict[str, Any],
    changed_files: list[str],
    *,
    base: str,
) -> dict[str, Any]:
    added: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []
    analyzed: list[str] = []
    copybook_dirs = _repo_copybook_dirs(repo, graph)

    for rel in changed_files:
        is_cobol, is_copybook = _is_cobol_diff_target(rel, graph)
        if not is_cobol:
            continue
        analyzed.append(rel)
        baseline_src = _git_show_file(repo, base, rel)
        current_path = repo / rel
        try:
            current_src = (
                current_path.read_text(encoding="utf-8", errors="replace")
                if current_path.is_file()
                else None
            )
        except OSError:
            logger.debug("could not read %s", current_path, exc_info=True)
            current_src = None

        before_rules = (
            _extract_rules_from_source(
                baseline_src, rel, copybook_dirs, is_copybook=is_copybook
            )
            if baseline_src is not None
            else []
        )
        after_rules = (
            _extract_rules_from_source(
                current_src, rel, copybook_dirs, is_copybook=is_copybook
            )
            if current_src is not None
            else []
        )
        file_added, file_removed, file_modified = _diff_file_rules(
            before_rules, after_rules
        )
        added.extend(file_added)
        removed.extend(file_removed)
        modified.extend(file_modified)

    return {
        "added": added,
        "removed": removed,
        "modified": modified,
        "filesAnalyzed": sorted(analyzed),
    }


# ---------------------------------------------------------------------------
# Mock suite discovery & safe subprocess execution
# ---------------------------------------------------------------------------


def _suite_target_name(cut_path: Path) -> str:
    """Target COBOL program name for a ``.cut`` suite (PROGRAM line or stem)."""
    try:
        text = cut_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        logger.debug("cannot read suite %s", cut_path, exc_info=True)
        text = ""
    for line in split_source_lines(text):
        match = _CUT_PROGRAM_RE.match(line)
        if match:
            target = match.group(1).replace("\\", "/")
            return PurePosixPath(target).stem.upper()
    return cut_path.name.split(".", 1)[0].upper()


def _discover_mock_coverage(
    repo: Path, graph: dict[str, Any], affected_programs: list[str]
) -> dict[str, Any]:
    """Match affected programs against ``.cut`` suites in *repo*."""
    suites_by_program: dict[str, list[str]] = defaultdict(list)
    for cut_path in scan_api.find_suites(repo):
        rel = cut_path.relative_to(repo).as_posix()
        target = _suite_target_name(cut_path)
        if target:
            suites_by_program[target].append(rel)

    graph_names = {
        str(f["p"]): str(f.get("name") or "").upper()
        for f in graph.get("files", [])
        if isinstance(f, dict) and isinstance(f.get("p"), str)
    }

    covered: list[str] = []
    uncovered: list[str] = []
    affected_suites: set[str] = set()
    for prog_path in affected_programs:
        stem = PurePosixPath(prog_path).stem.upper()
        graph_name = graph_names.get(prog_path, "")
        matches = list(suites_by_program.get(stem, ()))
        if graph_name and graph_name != stem:
            matches.extend(suites_by_program.get(graph_name, ()))
        if matches:
            covered.append(prog_path)
            affected_suites.update(matches)
        else:
            uncovered.append(prog_path)

    total = len(affected_programs)
    pct = 100.0 if total == 0 else round(len(covered) / total * 100.0, 1)
    return {
        "coveredPrograms": sorted(covered),
        "uncoveredPrograms": sorted(uncovered),
        "affectedSuites": sorted(affected_suites),
        "coveragePercent": pct,
        "run": None,
    }


def _parse_mock_run_output(
    returncode: int, stdout: str, stderr: str
) -> tuple[bool, int, int, str | None]:
    """Extract ``(ok, passed, failed, error)`` from ``lu mock run --format json``."""
    try:
        doc = json.loads(stdout)
    except ValueError:
        err = (stderr or stdout).strip()[:500] or f"lu mock run exited {returncode}"
        return (
            returncode == 0,
            0,
            (0 if returncode == 0 else 1),
            (None if returncode == 0 else err),
        )
    if not isinstance(doc, dict):
        return False, 0, 1, "lu mock run returned non-object JSON"

    passed = 0
    failed = 0
    reports = doc.get("reports")
    if isinstance(reports, list) and reports:
        for rep in reports:
            summary = rep.get("summary") if isinstance(rep, dict) else None
            if not isinstance(summary, dict):
                continue
            run_count = int(summary.get("testsRun") or 0)
            fail_count = int(summary.get("casesFailed") or 0) + int(
                summary.get("casesCrashed") or 0
            )
            failed += fail_count
            passed += max(0, run_count - fail_count)
    elif "passed" in doc or "failed" in doc:
        passed = int(doc.get("passed") or 0)
        failed = int(doc.get("failed") or 0)

    ok = returncode == 0 and bool(doc.get("ok", True)) and failed == 0
    error: str | None = None
    if not ok:
        problems = doc.get("problems")
        if isinstance(problems, list) and problems:
            first = problems[0]
            error = (
                str(first.get("message"))
                if isinstance(first, dict) and first.get("message")
                else str(first)
            )
        elif doc.get("error"):
            error = str(doc["error"])
        elif failed > 0:
            error = f"{failed} test case(s) failed"
        else:
            error = (stderr or "").strip()[:500] or f"exit code {returncode}"
    return ok, passed, failed, error


def _run_mock_suites(repo: Path, suites: list[str]) -> dict[str, Any]:
    """Execute each affected ``.cut`` suite via ``lu mock run`` subprocess."""
    if not suites:
        return {
            "executed": False,
            "suitesRun": 0,
            "suitesPassed": 0,
            "suitesFailed": 0,
            "casesPassed": 0,
            "casesFailed": 0,
            "suites": [],
        }

    cmd_prefix = lucille_command(repo)
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "NO_COLOR": "1"}
    suite_results: list[dict[str, Any]] = []
    suites_passed = 0
    suites_failed = 0
    cases_passed = 0
    cases_failed = 0

    for suite in suites:
        argv = [*cmd_prefix, "mock", "run", "--cut", suite, "--format", "json"]
        try:
            proc = subprocess.run(
                argv,
                cwd=repo,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                timeout=_MOCK_TIMEOUT_S,
                check=False,
            )
            ok, passed, failed, error = _parse_mock_run_output(
                proc.returncode, proc.stdout, proc.stderr
            )
            exit_code = proc.returncode
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.debug("mock run failed for %s", suite, exc_info=True)
            ok, passed, failed, error, exit_code = False, 0, 1, str(exc), 2

        if ok:
            suites_passed += 1
        else:
            suites_failed += 1
        cases_passed += passed
        cases_failed += failed
        suite_results.append(
            {
                "suite": suite,
                "ok": ok,
                "exitCode": exit_code,
                "passed": passed,
                "failed": failed,
                "error": error,
            }
        )

    return {
        "executed": True,
        "suitesRun": len(suites),
        "suitesPassed": suites_passed,
        "suitesFailed": suites_failed,
        "casesPassed": cases_passed,
        "casesFailed": cases_failed,
        "suites": suite_results,
    }


# ---------------------------------------------------------------------------
# Deterministic risk scoring
# ---------------------------------------------------------------------------


def _score_code_blast(
    blast: dict[str, list[str]], copybook_reach: int, reasons: list[str]
) -> int:
    score = 0
    prog_count = len(blast["programs"])
    cpy_count = len(blast["copybooks"])
    if copybook_reach >= 5:
        score += 4
        reasons.append(f"Shared copybook touches {copybook_reach} programs")
    elif copybook_reach >= 2:
        score += 2
        reasons.append(f"Shared copybook touches {copybook_reach} programs")
    elif cpy_count > 0:
        score += 1
        reasons.append(f"{cpy_count} copybook(s) changed")

    if copybook_reach < 2:
        if prog_count >= 6:
            score += 3
            reasons.append(f"{prog_count} programs in blast radius")
        elif prog_count >= 3:
            score += 2
            reasons.append(f"{prog_count} programs in blast radius")
        elif prog_count >= 1:
            score += 1
            reasons.append(f"{prog_count} program(s) affected")
    return score


def _score_ops_blast(blast: dict[str, list[str]], reasons: list[str]) -> int:
    score = 0
    online_count = len(blast["transactions"]) + len(blast["screens"])
    if online_count >= 3:
        score += 3
        reasons.append(
            f"{len(blast['transactions'])} CICS transaction(s) and "
            f"{len(blast['screens'])} screen(s) affected"
        )
    elif online_count >= 1:
        score += 2
        reasons.append(
            f"{len(blast['transactions'])} CICS transaction(s) / "
            f"{len(blast['screens'])} screen(s) affected"
        )

    batch_count = len(blast["batchJobs"])
    if batch_count >= 3:
        score += 2
        reasons.append(f"{batch_count} batch jobs affected")
    elif batch_count >= 1:
        score += 1
        reasons.append(f"{batch_count} batch job(s) affected")

    store_count = len(blast["db2Tables"]) + len(blast["datasets"])
    if store_count >= 3:
        score += 2
        reasons.append(
            f"{len(blast['db2Tables'])} DB2 table(s) and "
            f"{len(blast['datasets'])} dataset(s) affected"
        )
    elif store_count >= 1:
        score += 1
        reasons.append(f"{store_count} data store(s) affected")
    return score


def _score_blast_radius(
    blast: dict[str, list[str]], copybook_reach: int, reasons: list[str]
) -> int:
    return _score_code_blast(blast, copybook_reach, reasons) + _score_ops_blast(
        blast, reasons
    )


def _score_rules_and_mocks(
    rule_diff: dict[str, Any], mock_cov: dict[str, Any], reasons: list[str]
) -> tuple[int, bool]:
    score = 0
    removed = len(rule_diff["removed"])
    modified = len(rule_diff["modified"])
    added = len(rule_diff["added"])
    if removed >= 3:
        score += 3
        reasons.append(f"{removed} business rules removed")
    elif removed >= 1:
        score += 2
        reasons.append(f"{removed} business rule(s) removed")
    if modified >= 3:
        score += 3
        reasons.append(f"{modified} business rules modified")
    elif modified >= 1:
        score += 2
        reasons.append(f"{modified} business rule(s) modified")
    if added >= 1:
        score += 1
        reasons.append(f"{added} business rule(s) added")

    uncovered = len(mock_cov["uncoveredPrograms"])
    if uncovered >= 3:
        score += 3
        reasons.append(f"{uncovered} affected programs have no mock coverage")
    elif uncovered >= 1:
        score += 2
        reasons.append(f"{uncovered} affected program(s) have no mock coverage")

    mock_failed = False
    run_info = mock_cov.get("run")
    if isinstance(run_info, dict) and int(run_info.get("suitesFailed") or 0) > 0:
        mock_failed = True
        failed_suites = int(run_info["suitesFailed"])
        score += 5
        reasons.append(f"{failed_suites} affected mock suite(s) failed")
    return score, mock_failed


def _compute_risk(
    blast: dict[str, list[str]],
    copybook_reach: int,
    rule_diff: dict[str, Any],
    mock_cov: dict[str, Any],
) -> tuple[str, list[str]]:
    reasons: list[str] = []
    score = _score_blast_radius(blast, copybook_reach, reasons)
    extra_score, mock_failed = _score_rules_and_mocks(rule_diff, mock_cov, reasons)
    score += extra_score

    if not reasons:
        reasons.append("No mainframe artifacts affected")

    if score >= 9 or (mock_failed and score >= 7):
        level = "CRITICAL"
    elif score >= 6 or mock_failed:
        level = "HIGH"
    elif score >= 3:
        level = "MEDIUM"
    else:
        level = "LOW"
    return level, reasons


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def analyze_pr_impact(
    repo: str | Path,
    *,
    base: str = "HEAD",
    head: str | None = None,
    files: Sequence[str] | None = None,
    run_mocks: bool = False,
) -> dict[str, Any]:
    """Analyze pull-request change risk, blast radius, business-rule diff, and mocks."""
    repo_path = Path(repo).resolve()
    if not repo_path.is_dir():
        raise PrImpactError(f"repository directory not found: {repo}")

    changed_files = _resolve_changed_files(repo_path, base=base, head=head, files=files)
    graph = _build_workspace_graph(repo_path) if changed_files else {}
    blast, copybook_reach = _compute_blast_radius(graph, changed_files)
    rule_diff = _compute_business_rule_diff(repo_path, graph, changed_files, base=base)
    mock_cov = _discover_mock_coverage(repo_path, graph, blast["programs"])
    if run_mocks:
        mock_cov["run"] = _run_mock_suites(repo_path, mock_cov["affectedSuites"])
    risk_level, risk_reasons = _compute_risk(blast, copybook_reach, rule_diff, mock_cov)

    return {
        "schema": "pr-impact/report@1",
        "repo": str(repo_path),
        "base": base,
        "head": head,
        "changedFiles": changed_files,
        "blastRadius": blast,
        "businessRuleDiff": rule_diff,
        "mockCoverage": mock_cov,
        "riskLevel": risk_level,
        "riskReasons": risk_reasons,
    }


# ---------------------------------------------------------------------------
# Formatters: JSON, Text, Markdown
# ---------------------------------------------------------------------------


def format_json(report: dict[str, Any]) -> str:
    """Render *report* as pretty-printed JSON."""
    return json.dumps(report, indent=2, ensure_ascii=False) + "\n"


def _format_rule_line_text(prefix: str, entry: dict[str, Any]) -> str:
    loc = f"{entry['file']}:{entry['line']}" if entry.get("line") else entry["file"]
    para = f" ({entry['paragraph']})" if entry.get("paragraph") else ""
    return f"  {prefix} [{entry['kind']}] {loc}{para}: {entry['text']}"


def format_text(report: dict[str, Any]) -> str:
    """Render *report* as human-readable terminal text."""
    lines = [
        f"PR Impact Analysis — Risk: {report['riskLevel']}",
        f"Changed files ({len(report['changedFiles'])}): "
        + (", ".join(report["changedFiles"]) or "none"),
        "",
        "Risk reasons:",
        *(f"  - {reason}" for reason in report["riskReasons"]),
        "",
        "Blast radius:",
    ]
    blast = report["blastRadius"]
    rows = (
        ("Programs", blast["programs"]),
        ("Copybooks", blast["copybooks"]),
        ("CICS transactions", blast["transactions"]),
        ("Batch jobs", blast["batchJobs"]),
        ("Screens", blast["screens"]),
        ("DB2 tables", blast["db2Tables"]),
        ("Datasets", blast["datasets"]),
    )
    for label, items in rows:
        preview = ", ".join(items[:10])
        if len(items) > 10:
            preview += f", ... (+{len(items) - 10} more)"
        lines.append(f"  {label} ({len(items)}): {preview or 'none'}")

    diff = report["businessRuleDiff"]
    lines.extend(
        [
            "",
            f"Business-rule diff: +{len(diff['added'])} added, "
            f"~{len(diff['modified'])} modified, -{len(diff['removed'])} removed",
        ]
    )
    for entry in diff["added"]:
        lines.append(_format_rule_line_text("+", entry))
    for entry in diff["modified"]:
        lines.append(_format_rule_line_text("~", entry))
    for entry in diff["removed"]:
        lines.append(_format_rule_line_text("-", entry))

    mock = report["mockCoverage"]
    total = len(mock["coveredPrograms"]) + len(mock["uncoveredPrograms"])
    lines.extend(
        [
            "",
            f"Mock coverage: {len(mock['coveredPrograms'])}/{total} "
            f"({mock['coveragePercent']}%)",
            f"  Affected suites ({len(mock['affectedSuites'])}): "
            + (", ".join(mock["affectedSuites"]) or "none"),
        ]
    )
    if mock["uncoveredPrograms"]:
        lines.append("  Uncovered programs: " + ", ".join(mock["uncoveredPrograms"]))
    run_info = mock.get("run")
    if isinstance(run_info, dict):
        lines.append(
            f"  Mock run: {run_info['suitesPassed']}/{run_info['suitesRun']} suites passed "
            f"({run_info['casesPassed']} passed, {run_info['casesFailed']} failed)"
        )
    return "\n".join(lines) + "\n"


def _md_code_list(items: list[str], limit: int = 8) -> str:
    if not items:
        return "—"
    shown = [f"`{item}`" for item in items[:limit]]
    if len(items) > limit:
        shown.append(f"*+{len(items) - limit} more*")
    return ", ".join(shown)


def _append_md_rule_section(lines: list[str], diff: dict[str, Any]) -> None:
    lines.append("### Business-Rule Diff")
    lines.append("")
    if not (diff["added"] or diff["modified"] or diff["removed"]):
        lines.append("No business-rule changes detected.")
        lines.append("")
        return
    for label, symbol, bucket in (
        ("Added", "+", diff["added"]),
        ("Modified", "~", diff["modified"]),
        ("Removed", "-", diff["removed"]),
    ):
        if not bucket:
            continue
        lines.append(f"**{label} ({len(bucket)}):**")
        for entry in bucket:
            loc = (
                f"`{entry['file']}:{entry['line']}`"
                if entry.get("line")
                else f"`{entry['file']}`"
            )
            para = f" (`{entry['paragraph']}`)" if entry.get("paragraph") else ""
            lines.append(
                f"- `{symbol}` **{entry['kind']}** {loc}{para}: {entry['text']}"
            )
        lines.append("")


def _append_md_mock_section(lines: list[str], mock: dict[str, Any]) -> None:
    total = len(mock["coveredPrograms"]) + len(mock["uncoveredPrograms"])
    lines.append(
        f"### Mock Test Coverage ({len(mock['coveredPrograms'])}/{total} — "
        f"{mock['coveragePercent']}%)"
    )
    lines.append("")
    if total == 0:
        lines.append("No affected programs require mock coverage.")
        lines.append("")
    else:
        for prog in mock["coveredPrograms"]:
            lines.append(f"- [x] `{prog}`")
        for prog in mock["uncoveredPrograms"]:
            lines.append(f"- [ ] `{prog}` *(no `.cut` suite found)*")
        lines.append("")
    if mock["affectedSuites"]:
        lines.append(
            "**Affected suites:** " + _md_code_list(mock["affectedSuites"], limit=20)
        )
        lines.append("")
    run_info = mock.get("run")
    if isinstance(run_info, dict) and run_info.get("executed"):
        lines.append(
            f"**Mock run:** {run_info['suitesPassed']}/{run_info['suitesRun']} suites passed "
            f"({run_info['casesPassed']} cases passed, {run_info['casesFailed']} failed)"
        )
        lines.append("")
        for suite in run_info.get("suites", []):
            status = "PASS" if suite["ok"] else "FAIL"
            detail = f" — {suite['error']}" if suite.get("error") else ""
            lines.append(
                f"- `{status}` `{suite['suite']}` "
                f"({suite['passed']} passed, {suite['failed']} failed){detail}"
            )
        lines.append("")


def format_markdown(report: dict[str, Any]) -> str:
    """Render *report* as GitHub PR comment Markdown."""
    risk = report["riskLevel"]
    lines = [
        f"## Lucille PR Impact Report — Risk: `{risk}`",
        "",
        "### Risk Drivers",
        "",
        *(f"- {reason}" for reason in report["riskReasons"]),
        "",
        "### Blast Radius",
        "",
        "| Category | Count | Affected |",
        "| --- | ---: | --- |",
    ]
    blast = report["blastRadius"]
    categories = (
        ("Changed Files", report["changedFiles"]),
        ("Programs", blast["programs"]),
        ("Copybooks", blast["copybooks"]),
        ("CICS Transactions", blast["transactions"]),
        ("Batch Jobs / PROCs", blast["batchJobs"]),
        ("Screens", blast["screens"]),
        ("DB2 Tables", blast["db2Tables"]),
        ("Datasets & Stores", blast["datasets"]),
    )
    for label, items in categories:
        lines.append(f"| {label} | {len(items)} | {_md_code_list(items)} |")
    lines.append("")
    _append_md_rule_section(lines, report["businessRuleDiff"])
    _append_md_mock_section(lines, report["mockCoverage"])
    return "\n".join(lines).rstrip() + "\n"
