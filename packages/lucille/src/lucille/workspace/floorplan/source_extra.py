"""Workspace-wide source search, git diff, and contract resolution helpers.

Provides the backends for ``GET /api/source/grep``, ``GET /api/source/git``,
and ``GET /api/source/contract``, reusing :mod:`lucille.workspace.floorplan.source`
for path normalization, containment, secret denylisting, ``exclude_dirs``
enforcement, bounded regular-file reads, binary/EBCDIC decoding, line splitting,
and O(N) source analysis.
"""

from __future__ import annotations

import logging
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from lucille.core.lines import split_source_lines
from lucille.core.paths import find_executable
from lucille.workspace.floorplan import source

logger = logging.getLogger(__name__)

#: Upper bound on total matches returned by ``/api/source/grep``.
MAX_GREP_LIMIT = 500
#: Upper bound on workspace files scanned by ``/api/source/grep``.
MAX_GREP_FILE_LIMIT = 2000
#: Maximum matches kept per individual file so one huge file cannot crowd out others.
MAX_MATCHES_PER_FILE = 25
#: Maximum characters kept in a single grep match snippet.
MAX_SNIPPET_CHARS = 240
#: Default wall-clock budget in seconds for ``/api/source/grep``.
DEFAULT_GREP_TIMEOUT_S = 5.0

#: Maximum length of a git ``base`` ref argument.
MAX_BASE_REF_CHARS = 120
#: Maximum unified-0 hunks returned by ``/api/source/git``.
MAX_DIFF_HUNKS = 200
#: Maximum total lines captured across hunks or untracked files.
MAX_DIFF_LINES = 2000
#: Timeout in seconds for each ``git`` subprocess invocation.
GIT_TIMEOUT_SECONDS = 5

_LANG_ALIASES: dict[str, str] = {
    "hlasm": "assembler",
    "asm": "assembler",
    "pl1": "pl/i",
    "defs": "definition",
}
_BASE_REF_RE = re.compile(r"^[A-Za-z0-9._/~^-]+$")
_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


# ---- Workspace-wide grep ----


def _build_node_domains(graph: dict[str, Any] | None) -> dict[str, set[str]]:
    """Map each node id to lowercased ids and labels along its ancestor chain."""
    raw_nodes = (graph or {}).get("nodes") or []
    nodes_by_id: dict[str, dict[str, Any]] = {}
    for node in raw_nodes:
        if isinstance(node, dict) and isinstance(node.get("id"), str):
            nodes_by_id[node["id"]] = node
    domains: dict[str, set[str]] = {}
    for node_id in nodes_by_id:
        tokens: set[str] = set()
        cur: str | None = node_id
        visited: set[str] = set()
        while cur and cur not in visited:
            visited.add(cur)
            tokens.add(cur.lower())
            node = nodes_by_id.get(cur)
            if node is None:
                break
            label = node.get("label")
            if isinstance(label, str) and label.strip():
                tokens.add(label.strip().lower())
            parent = node.get("parent")
            cur = parent if isinstance(parent, str) and parent else None
        domains[node_id] = tokens
    return domains


def _matches_filters(
    entry: dict[str, Any],
    lang_norm: str,
    domain_norm: str,
    node_domains: dict[str, set[str]],
) -> bool:
    if lang_norm:
        raw_lang = str(entry.get("l") or "").strip().lower()
        file_lang = _LANG_ALIASES.get(raw_lang, raw_lang)
        file_kind = str(entry.get("kind") or "").strip().lower()
        if lang_norm not in (file_lang, file_kind):
            return False
    if domain_norm:
        owner = str(entry.get("n") or "").strip()
        if not owner:
            return False
        tokens = node_domains.get(owner) or {owner.lower()}
        if domain_norm not in tokens:
            return False
    return True


def _trim_snippet(line_text: str, start: int, end: int) -> tuple[str, int, int]:
    """Trim *line_text* to ``<= MAX_SNIPPET_CHARS`` while keeping ``[start, end]`` valid."""
    if len(line_text) <= MAX_SNIPPET_CHARS:
        return line_text, start, end
    if end <= MAX_SNIPPET_CHARS:
        return line_text[:MAX_SNIPPET_CHARS], start, end
    win_start = max(0, start - 80)
    win_end = min(len(line_text), win_start + MAX_SNIPPET_CHARS)
    snippet = line_text[win_start:win_end]
    adj_start = max(0, start - win_start)
    adj_end = min(len(snippet), max(adj_start, end - win_start))
    return snippet, adj_start, adj_end


def _scan_file_matches(
    lines: list[str],
    pattern: re.Pattern[str],
    remaining_global: int,
    *,
    deadline: float | None = None,
) -> tuple[list[dict[str, Any]], int, bool, bool]:
    """Scan *lines* for *pattern*, capping matches per file, globally, and by deadline."""
    matches: list[dict[str, Any]] = []
    total_in_file = 0
    max_for_file = min(MAX_MATCHES_PER_FILE, remaining_global)
    for lineno, line_text in enumerate(lines, 1):
        pos = 0
        line_len = len(line_text)
        while pos <= line_len:
            if deadline is not None and time.monotonic() >= deadline:
                return matches, total_in_file, False, True
            m = pattern.search(line_text, pos)
            if m is None:
                break
            m_start, m_end = m.start(), m.end()
            total_in_file += 1
            if len(matches) >= max_for_file:
                return matches, total_in_file, len(matches) >= remaining_global, False
            snippet, adj_s, adj_e = _trim_snippet(line_text, m_start, m_end)
            matches.append(
                {"line": lineno, "start": adj_s, "end": adj_e, "text": snippet}
            )
            pos = m_end if m_end > m_start else m_start + 1
    return matches, total_in_file, False, False


def _candidate_entries(
    graph: dict[str, Any] | None,
    lang_norm: str,
    domain_norm: str,
) -> list[dict[str, Any]]:
    node_domains = _build_node_domains(graph) if domain_norm else {}
    seen: set[str] = set()
    candidates: list[dict[str, Any]] = []
    for entry in (graph or {}).get("files") or []:
        if not isinstance(entry, dict):
            continue
        raw_p = entry.get("p")
        if not isinstance(raw_p, str) or not raw_p or raw_p in seen:
            continue
        if not _matches_filters(entry, lang_norm, domain_norm, node_domains):
            continue
        seen.add(raw_p)
        candidates.append(entry)
    return candidates


def grep_workspace_sources(
    repo: Path,
    graph: dict[str, Any] | None,
    query: str,
    *,
    case_sensitive: bool = False,
    use_regex: bool = False,
    lang: str = "",
    domain: str = "",
    limit: int = 200,
    file_limit: int = 500,
    exclude_dirs: tuple[Path, ...] = (),
    timeout_s: float = DEFAULT_GREP_TIMEOUT_S,
) -> dict[str, Any]:
    """Search across mapped workspace source files for ``GET /api/source/grep``."""
    pattern = source.compile_search_pattern(
        query, case_sensitive=case_sensitive, regex=use_regex
    )
    max_matches = max(1, min(limit, MAX_GREP_LIMIT))
    max_files = max(1, min(file_limit, MAX_GREP_FILE_LIMIT))
    lang_clean = lang.strip()
    domain_clean = domain.strip()
    lang_norm = _LANG_ALIASES.get(lang_clean.lower(), lang_clean.lower())
    domain_norm = domain_clean.lower()

    candidates = _candidate_entries(graph, lang_norm, domain_norm)
    results: list[dict[str, Any]] = []
    total_matches = 0
    files_scanned = 0
    truncated = False
    deadline = time.monotonic() + timeout_s

    for entry in candidates:
        if (
            total_matches >= max_matches
            or files_scanned >= max_files
            or time.monotonic() >= deadline
        ):
            truncated = True
            break
        raw_path = str(entry["p"])
        try:
            rel_posix, lines, _enc = source.read_source_lines(
                repo, raw_path, exclude_dirs=exclude_dirs
            )
        except (source.SourceError, OSError):
            logger.debug("skipping %s during workspace grep", raw_path, exc_info=True)
            continue
        files_scanned += 1
        remaining = max_matches - total_matches
        file_matches, total_in_file, hit_global, hit_deadline = _scan_file_matches(
            lines, pattern, remaining, deadline=deadline
        )
        if file_matches:
            pure = PurePosixPath(rel_posix)
            results.append(
                {
                    "path": rel_posix,
                    "name": str(entry.get("name") or pure.stem or pure.name),
                    "language": str(entry.get("l") or "text"),
                    "kind": str(entry.get("kind") or ""),
                    "matches": file_matches,
                    "totalInFile": total_in_file,
                }
            )
            total_matches += len(file_matches)
        if hit_global or hit_deadline or total_in_file > MAX_MATCHES_PER_FILE:
            truncated = True
        if hit_global or hit_deadline:
            break

    return {
        "query": query,
        "caseSensitive": case_sensitive,
        "regex": use_regex,
        "lang": lang_clean,
        "domain": domain_clean,
        "results": results,
        "totalMatches": total_matches,
        "filesMatched": len(results),
        "filesScanned": files_scanned,
        "truncated": truncated,
    }


# ---- Per-file git diff gutter ----


def _validate_base_ref(base: str) -> str:
    if (
        not isinstance(base, str)
        or not base
        or len(base) > MAX_BASE_REF_CHARS
        or base.startswith("-")
        or ".." in base
        or not _BASE_REF_RE.match(base)
    ):
        raise source.SourceError("invalid git base ref", code="bad_request", status=400)
    return base


def _has_git_dir(repo: Path) -> bool:
    """True when *repo* or any ancestor contains a ``.git`` directory or file."""
    resolved = repo.resolve()
    return any(
        (candidate / ".git").exists() for candidate in (resolved, *resolved.parents)
    )


def _run_git(repo: Path, args: list[str]) -> subprocess.CompletedProcess[str] | None:
    git_bin = find_executable("git", exclude=[repo])
    if git_bin is None:
        return None
    try:
        return subprocess.run(
            [git_bin, "-c", "core.fsmonitor=false", *args],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        logger.debug("git command failed: %s", args, exc_info=True)
        return None


def _parse_hunk_header(
    line: str,
    added: list[int],
    modified: list[int],
    deleted_after: list[int],
) -> dict[str, Any] | None:
    m = _HUNK_HEADER_RE.match(line)
    if m is None:
        return None
    old_start = int(m.group(1))
    old_count = int(m.group(2)) if m.group(2) is not None else 1
    new_start = int(m.group(3))
    new_count = int(m.group(4)) if m.group(4) is not None else 1
    if old_count == 0 and new_count > 0:
        cap = max(0, MAX_DIFF_LINES - len(added))
        added.extend(range(new_start, new_start + min(new_count, cap)))
    elif old_count > 0 and new_count > 0:
        cap = max(0, MAX_DIFF_LINES - len(modified))
        modified.extend(range(new_start, new_start + min(new_count, cap)))
    elif old_count > 0 and new_count == 0:
        deleted_after.append(new_start)
    return {
        "oldStart": old_start,
        "oldCount": old_count,
        "newStart": new_start,
        "newCount": new_count,
        "oldLines": [],
        "newLines": [],
    }


def _parse_unified0_diff(
    diff_text: str,
) -> tuple[list[int], list[int], list[int], list[dict[str, Any]]]:
    added: list[int] = []
    modified: list[int] = []
    deleted_after: list[int] = []
    hunks: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    line_budget = MAX_DIFF_LINES
    for line in split_source_lines(diff_text):
        if line.startswith("@@ "):
            if len(hunks) >= MAX_DIFF_HUNKS or line_budget <= 0:
                break
            current = _parse_hunk_header(line, added, modified, deleted_after)
            if current is not None:
                hunks.append(current)
            continue
        if current is None:
            continue
        if line.startswith("diff --git "):
            current = None
        elif line.startswith("-") and line_budget > 0:
            current["oldLines"].append(line[1:])
            line_budget -= 1
        elif line.startswith("+") and line_budget > 0:
            current["newLines"].append(line[1:])
            line_budget -= 1
    return added, modified, deleted_after, hunks


def _untracked_payload(
    repo: Path,
    rel_posix: str,
    base: str,
    exclude_dirs: tuple[Path, ...],
) -> dict[str, Any]:
    try:
        _rel, lines, _enc = source.read_source_lines(
            repo, rel_posix, exclude_dirs=exclude_dirs
        )
    except (source.SourceError, OSError):
        logger.debug("could not read untracked file %s", rel_posix, exc_info=True)
        lines = []
    capped = lines[:MAX_DIFF_LINES]
    added = list(range(1, len(capped) + 1))
    hunks = (
        [
            {
                "oldStart": 0,
                "oldCount": 0,
                "newStart": 1,
                "newCount": len(capped),
                "oldLines": [],
                "newLines": capped,
            }
        ]
        if capped
        else []
    )
    return {
        "available": True,
        "path": rel_posix,
        "base": base,
        "status": "untracked",
        "added": added,
        "modified": [],
        "deletedAfter": [],
        "hunks": hunks,
    }


def _ensure_existing_file(resolved: Path) -> None:
    if not resolved.exists() or resolved.is_dir():
        raise source.SourceError("File not found", code="not_found", status=404)


def read_source_git_diff(
    repo: Path,
    raw_path: str,
    *,
    base: str = "HEAD",
    exclude_dirs: tuple[Path, ...] = (),
) -> dict[str, Any]:
    """Return git diff gutter markers and hunks for one file (``GET /api/source/git``)."""
    rel_posix, resolved = source.resolve_safe_path(
        repo, raw_path, exclude_dirs=exclude_dirs
    )
    _ensure_existing_file(resolved)
    validated_base = _validate_base_ref(base)
    if not _has_git_dir(repo):
        return {"available": False, "reason": "not_git_repo"}
    probe = _run_git(repo, ["rev-parse", "--is-inside-work-tree"])
    if probe is None:
        return {"available": False, "reason": "git_unavailable"}
    if probe.returncode != 0 or probe.stdout.strip() != "true":
        return {"available": False, "reason": "not_git_repo"}
    status_proc = _run_git(repo, ["status", "--porcelain", "--", rel_posix])
    if status_proc is None:
        return {"available": False, "reason": "git_unavailable"}
    if status_proc.returncode != 0:
        return {"available": False, "reason": "not_git_repo"}
    status_lines = split_source_lines(status_proc.stdout)
    if any(ln.startswith("?? ") for ln in status_lines):
        return _untracked_payload(repo, rel_posix, validated_base, exclude_dirs)
    diff_proc = _run_git(
        repo,
        [
            "diff",
            "--unified=0",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            validated_base,
            "--",
            rel_posix,
        ],
    )
    if diff_proc is None:
        return {"available": False, "reason": "git_unavailable"}
    if diff_proc.returncode != 0:
        return {"available": False, "reason": "diff_failed"}
    added, modified, deleted_after, hunks = _parse_unified0_diff(diff_proc.stdout)
    status = "modified" if (hunks or added or modified or deleted_after) else "clean"
    return {
        "available": True,
        "path": rel_posix,
        "base": validated_base,
        "status": status,
        "added": added,
        "modified": modified,
        "deletedAfter": deleted_after,
        "hunks": hunks,
    }


# ---- Cross-file contract resolution (GET /api/source/contract) ----

_CONTRACT_KINDS = frozenset({"auto", "call", "jcl", "data", "copy"})
_COPYBOOK_EXTS = frozenset({".cpy", ".copy", ".inc"})
_SQL_WRITE_OPS = frozenset({"INSERT", "UPDATE", "DELETE"})
_FILE_WRITE_OPS = frozenset({"WRITE", "REWRITE", "DELETE"})
_COPY_STMT_RE = re.compile(
    r"(?<![A-Z0-9-])COPY\s+['\"]?([A-Z0-9@#$][A-Z0-9@#$_-]*)['\"]?",
    re.IGNORECASE,
)
_SQL_INCLUDE_RE = re.compile(
    r"(?<![A-Z0-9-])INCLUDE\s+['\"]?([A-Z0-9@#$][A-Z0-9@#$_-]*)['\"]?",
    re.IGNORECASE,
)
_EXEC_SQL_RE = re.compile(r"(?<![A-Z0-9-])EXEC\s+SQL(?![A-Z0-9-])", re.IGNORECASE)
_END_EXEC_RE = re.compile(r"(?<![A-Z0-9-])END-EXEC(?![A-Z0-9-])", re.IGNORECASE)
_REC_01_RE = re.compile(r"^\s*01\s+([A-Z0-9][A-Z0-9-]*)\b", re.IGNORECASE)
_FD_LINE_RE = re.compile(r"^\s*FD\s+([A-Z0-9][A-Z0-9-]*)\b", re.IGNORECASE)
_PROC_DIV_RE = re.compile(r"^\s*PROCEDURE\s+DIVISION\b", re.IGNORECASE)


@dataclass(frozen=True)
class _ContractSide:
    path: str
    name: str
    language: str
    file_kind: str
    lines: list[str]
    analysis: dict[str, Any]

    @property
    def stem(self) -> str:
        return PurePosixPath(self.path).stem.upper()


def _load_contract_side(
    repo: Path,
    graph: dict[str, Any] | None,
    raw_path: str,
    param_name: str,
    exclude_dirs: tuple[Path, ...],
) -> _ContractSide:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise source.SourceError(
            f"{param_name} is required", code="bad_request", status=400
        )
    rel_posix, _resolved = source.resolve_safe_path(
        repo, raw_path, exclude_dirs=exclude_dirs
    )
    rel_posix, lines, _enc = source.read_source_lines(
        repo, rel_posix, exclude_dirs=exclude_dirs
    )
    name, language, file_kind, _in_map = source.file_metadata(rel_posix, graph)
    analysis = source.extract_analysis(lines, language)
    return _ContractSide(
        path=rel_posix,
        name=name,
        language=language,
        file_kind=file_kind,
        lines=lines,
        analysis=analysis,
    )


def _data_names_match(candidate: str, target_upper: str) -> bool:
    cand = candidate.upper()
    if not cand or not target_upper:
        return False
    if cand == target_upper:
        return True
    if cand.split("(", 1)[0] == target_upper.split("(", 1)[0]:
        return True
    return (
        cand.count(".") <= 1
        and target_upper.count(".") <= 1
        and cand.split(".")[-1] == target_upper.split(".")[-1]
    )


def _side_has_data_target(side: _ContractSide, target_upper: str) -> bool:
    analysis = side.analysis
    for op in analysis.get("sqlOps") or []:
        if _data_names_match(str(op.get("table") or ""), target_upper):
            return True
    for op in analysis.get("fileOps") or []:
        if _data_names_match(str(op.get("fileName") or ""), target_upper):
            return True
    for asgn in analysis.get("assigns") or []:
        if _data_names_match(str(asgn.get("dd") or ""), target_upper) or (
            _data_names_match(str(asgn.get("fileName") or ""), target_upper)
        ):
            return True
    for dd in analysis.get("dds") or []:
        if _data_names_match(str(dd.get("dd") or ""), target_upper) or (
            _data_names_match(str(dd.get("dsn") or ""), target_upper)
        ):
            return True
    return False


def _infer_contract_kind(
    left: _ContractSide, right: _ContractSide, target_upper: str
) -> str:
    if left.language.lower() == "jcl" and right.language.lower() != "jcl":
        return "jcl"
    if (
        PurePosixPath(right.path).suffix.lower() in _COPYBOOK_EXTS
        or right.file_kind.lower() == "copybook"
    ):
        return "copy"
    if target_upper:
        if _side_has_data_target(left, target_upper) or _side_has_data_target(
            right, target_upper
        ):
            return "data"
        call_targets = {
            str(c.get("target") or "").upper() for c in left.analysis.get("calls") or []
        }
        if (
            target_upper not in {right.stem, right.name.upper()}
            and target_upper not in call_targets
        ):
            return "data"
    return "call"


def _resolve_call_contract(
    left: _ContractSide, right: _ContractSide, target_upper: str
) -> tuple[str, str, int, str, int, str]:
    calls = left.analysis.get("calls") or []
    wanted = [x for x in (target_upper, right.name.upper(), right.stem) if x]
    matched: dict[str, Any] | None = None
    for cand in wanted:
        matched = next(
            (c for c in calls if str(c.get("target") or "").upper() == cand),
            None,
        )
        if matched is not None:
            break
    if matched is not None:
        sym = str(matched["target"]).upper()
        left_line = int(matched["line"])
        ckind = str(matched.get("kind") or "CALL")
        left_label = (
            f"CALL '{sym}'"
            if ckind == "CALL"
            else f"EXEC CICS {ckind.removeprefix('CICS_')} '{sym}'"
        )
        title_left = left_label
    else:
        sym = target_upper or right.name.upper() or right.stem
        left_line = 1
        left_label = left.name
        title_left = f"CALL '{sym}'"
    right_line, right_label = _cobol_entry_anchor(right)
    title = f"{title_left} ↔ {right_label}"
    return sym, title, left_line, left_label, right_line, right_label


def _cobol_entry_anchor(side: _ContractSide) -> tuple[int, str]:
    analysis = side.analysis
    if analysis.get("procUsingLine"):
        return int(analysis["procUsingLine"]), "PROCEDURE DIVISION USING"
    if analysis.get("linkageLine"):
        return int(analysis["linkageLine"]), "LINKAGE SECTION"
    if analysis.get("procLine"):
        return int(analysis["procLine"]), "PROCEDURE DIVISION"
    return 1, side.name


def _find_jcl_dd(
    left: _ContractSide,
    target_upper: str,
    right_names: set[str],
    dd_aliases: set[str],
) -> dict[str, Any] | None:
    if not target_upper and not dd_aliases:
        return None
    names = {n for n in (target_upper, *dd_aliases) if n}
    fallback: dict[str, Any] | None = None
    for step in left.analysis.get("steps") or []:
        step_matches = str(step.get("pgm") or "").upper() in right_names
        for dd in step.get("dds") or []:
            dd_name = str(dd.get("dd") or "").upper()
            dsn = str(dd.get("dsn") or "").upper()
            if any(
                _data_names_match(dd_name, n) or _data_names_match(dsn, n)
                for n in names
            ):
                if step_matches:
                    return dict(dd)
                if fallback is None:
                    fallback = dict(dd)
    if fallback is not None:
        return fallback
    for dd in left.analysis.get("dds") or []:
        dd_name = str(dd.get("dd") or "").upper()
        dsn = str(dd.get("dsn") or "").upper()
        if any(
            _data_names_match(dd_name, n) or _data_names_match(dsn, n) for n in names
        ):
            return dict(dd)
    return None


def _cobol_dd_anchor(
    right: _ContractSide, dd_name: str, target_upper: str
) -> tuple[int, str]:
    for asgn in right.analysis.get("assigns") or []:
        if str(asgn.get("dd") or "").upper() == dd_name:
            return int(asgn["line"]), f"ASSIGN TO {dd_name}"
    wanted = {n for n in (dd_name, target_upper) if n}
    for fd in right.analysis.get("fds") or []:
        fname = str(fd.get("fileName") or "").upper()
        if fname in wanted:
            return int(fd["line"]), f"FD {fname}"
    if right.analysis.get("procLine"):
        return int(right.analysis["procLine"]), "PROCEDURE DIVISION"
    return 1, right.name


def _resolve_jcl_contract(
    left: _ContractSide, right: _ContractSide, target_upper: str
) -> tuple[str, str, int, str, int, str]:
    right_names = {right.stem, right.name.upper()}
    dd_aliases = {
        str(asgn.get("dd") or "").upper()
        for asgn in right.analysis.get("assigns") or []
        if target_upper and str(asgn.get("fileName") or "").upper() == target_upper
    }
    matched_dd = _find_jcl_dd(left, target_upper, right_names, dd_aliases)
    if matched_dd is not None:
        dd_name = str(matched_dd["dd"]).upper()
        left_line = int(matched_dd["line"])
        left_label = f"JCL DD {dd_name}"
        right_line, right_label = _cobol_dd_anchor(right, dd_name, target_upper)
        return (
            dd_name,
            f"JCL DD {dd_name} ↔ {right_label}",
            left_line,
            left_label,
            right_line,
            right_label,
        )
    step = _find_jcl_step(left, right_names, target_upper)
    if step is not None:
        left_line = int(step["line"])
        exec_sym = str(step.get("pgm") or step.get("proc") or right.name).upper()
        verb = "EXEC PGM" if step.get("pgm") else "EXEC PROC"
        left_label = f"{verb}={exec_sym}"
        title_left = left_label
    else:
        exec_sym = target_upper or right.name.upper() or right.stem
        left_line = 1
        left_label = left.name
        title_left = f"EXEC PGM={exec_sym}"
    right_line, right_label = _cobol_dd_anchor(right, target_upper, target_upper)
    return (
        exec_sym,
        f"{title_left} ↔ {right_label}",
        left_line,
        left_label,
        right_line,
        right_label,
    )


def _find_jcl_step(
    left: _ContractSide, right_names: set[str], target_upper: str
) -> dict[str, Any] | None:
    wanted = {n for n in (*right_names, target_upper) if n}
    for step in left.analysis.get("steps") or []:
        pgm = str(step.get("pgm") or "").upper()
        proc = str(step.get("proc") or "").upper()
        if (pgm and pgm in wanted) or (proc and proc in wanted):
            return dict(step)
    return None


def _expand_data_aliases(side: _ContractSide, target_names: set[str]) -> set[str]:
    if not target_names:
        return set()
    names = set(target_names)
    for asgn in side.analysis.get("assigns") or []:
        dd = str(asgn.get("dd") or "").upper()
        fname = str(asgn.get("fileName") or "").upper()
        if any(
            _data_names_match(dd, n) or _data_names_match(fname, n)
            for n in target_names
        ):
            if dd:
                names.add(dd)
            if fname:
                names.add(fname)
    if side.language.lower() == "cobol" and side.analysis.get("fds"):
        current_fd = ""
        for _lineno, code in source.cobol_code_lines(side.lines):
            if _PROC_DIV_RE.match(code):
                break
            m_fd = _FD_LINE_RE.match(code)
            if m_fd:
                current_fd = m_fd.group(1).upper()
                continue
            if current_fd and any(_data_names_match(current_fd, n) for n in names):
                m_rec = _REC_01_RE.match(code)
                if m_rec:
                    names.add(m_rec.group(1).upper())
                    current_fd = ""
    return names


def _matches_any(cand: str, names: set[str]) -> bool:
    return True if not names else any(_data_names_match(cand, n) for n in names)


def _find_preferred_data_op(
    analysis: dict[str, Any], names: set[str], *, prefer_write: bool
) -> tuple[int, str] | None:
    sql_ops = _SQL_WRITE_OPS if prefer_write else frozenset({"SELECT"})
    file_ops = _FILE_WRITE_OPS if prefer_write else frozenset({"READ"})
    dd_modes = ("write", "both") if prefer_write else ("read", "both")
    for op in analysis.get("sqlOps") or []:
        if str(op.get("op") or "").upper() in sql_ops and _matches_any(
            str(op.get("table") or ""), names
        ):
            return int(op["line"]), str(op["op"]).upper()
    for op in analysis.get("fileOps") or []:
        if str(op.get("op") or "").upper() in file_ops and _matches_any(
            str(op.get("fileName") or ""), names
        ):
            return int(op["line"]), str(op["op"]).upper()
    for step in analysis.get("steps") or []:
        for dd in step.get("dds") or []:
            if dd.get("mode") in dd_modes and (
                _matches_any(str(dd.get("dd") or ""), names)
                or _matches_any(str(dd.get("dsn") or ""), names)
            ):
                return int(dd["line"]), ("WRITE" if prefer_write else "READ")
    return None


def _find_fallback_data_op(
    analysis: dict[str, Any], names: set[str]
) -> tuple[int, str] | None:
    for op in analysis.get("sqlOps") or []:
        if _matches_any(str(op.get("table") or ""), names):
            return int(op["line"]), str(op["op"]).upper()
    for op in analysis.get("fileOps") or []:
        if _matches_any(str(op.get("fileName") or ""), names):
            return int(op["line"]), str(op["op"]).upper()
    for asgn in analysis.get("assigns") or []:
        if _matches_any(str(asgn.get("dd") or ""), names) or _matches_any(
            str(asgn.get("fileName") or ""), names
        ):
            return int(asgn["line"]), "ASSIGN"
    for fd in analysis.get("fds") or []:
        if _matches_any(str(fd.get("fileName") or ""), names):
            return int(fd["line"]), "FD"
    for dd in analysis.get("dds") or []:
        if _matches_any(str(dd.get("dd") or ""), names) or _matches_any(
            str(dd.get("dsn") or ""), names
        ):
            return int(dd["line"]), "DD"
    return None


def _pick_data_anchor(
    side: _ContractSide, target_names: set[str], *, prefer_write: bool
) -> tuple[int, str]:
    names = _expand_data_aliases(side, target_names)
    hit = _find_preferred_data_op(side.analysis, names, prefer_write=prefer_write)
    if hit is not None:
        return hit
    fallback = _find_fallback_data_op(side.analysis, names)
    if fallback is not None:
        return fallback
    return 1, ("WRITE" if prefer_write else "READ")


def _infer_shared_data_target(left: _ContractSide, right: _ContractSide) -> str:
    left_tables = [
        str(op.get("table") or "").upper()
        for op in left.analysis.get("sqlOps") or []
        if op.get("table")
    ]
    right_tables = {
        str(op.get("table") or "").upper()
        for op in right.analysis.get("sqlOps") or []
        if op.get("table")
    }
    for tbl in left_tables:
        if any(_data_names_match(tbl, rt) for rt in right_tables):
            return tbl
    left_dds = [
        str(a.get("dd") or "").upper()
        for a in left.analysis.get("assigns") or []
        if a.get("dd")
    ]
    right_dds = {
        str(a.get("dd") or "").upper()
        for a in right.analysis.get("assigns") or []
        if a.get("dd")
    }
    for dd in left_dds:
        if dd in right_dds:
            return dd
    return left_tables[0] if left_tables else (left_dds[0] if left_dds else "DATA")


def _resolve_data_contract(
    left: _ContractSide, right: _ContractSide, target_upper: str
) -> tuple[str, str, int, str, int, str]:
    disp_target = target_upper or _infer_shared_data_target(left, right)
    target_names = (
        {target_upper}
        if target_upper
        else ({disp_target} if disp_target != "DATA" else set())
    )
    left_line, left_op = _pick_data_anchor(left, target_names, prefer_write=True)
    right_line, right_op = _pick_data_anchor(right, target_names, prefer_write=False)
    title = f"{disp_target}: {left_op} ↔ {right_op}"
    return (
        disp_target,
        title,
        left_line,
        f"{left_op} {disp_target}",
        right_line,
        f"{right_op} {disp_target}",
    )


def _find_copy_line(side: _ContractSide, sym: str) -> tuple[int, str]:
    rows = (
        source.cobol_code_lines(side.lines)
        if side.language.lower() == "cobol"
        else list(enumerate(side.lines, 1))
    )
    in_exec_sql = False
    for lineno, code in rows:
        m_copy = _COPY_STMT_RE.search(code)
        if m_copy and m_copy.group(1).upper() == sym:
            return lineno, f"COPY {sym}"
        has_sql = bool(_EXEC_SQL_RE.search(code))
        if has_sql or in_exec_sql:
            m_inc = _SQL_INCLUDE_RE.search(code)
            if m_inc and m_inc.group(1).upper() == sym:
                return lineno, f"EXEC SQL INCLUDE {sym}"
            in_exec_sql = not bool(_END_EXEC_RE.search(code))
    return 1, side.name


def _find_first_01_record(side: _ContractSide) -> tuple[int, str]:
    rows = (
        source.cobol_code_lines(side.lines)
        if side.language.lower() == "cobol"
        else list(enumerate(side.lines, 1))
    )
    for lineno, code in rows:
        m_rec = _REC_01_RE.match(code)
        if m_rec:
            return lineno, f"01 {m_rec.group(1).upper()}"
    return 1, side.name


def _resolve_copy_contract(
    left: _ContractSide, right: _ContractSide, target_upper: str
) -> tuple[str, str, int, str, int, str]:
    sym = target_upper or right.name.upper() or right.stem
    left_line, left_label = _find_copy_line(left, sym)
    right_line, right_label = _find_first_01_record(right)
    title = f"COPY {sym} ↔ {right.name}"
    return sym, title, left_line, left_label, right_line, right_label


def resolve_source_contract(
    repo: Path,
    graph: dict[str, Any] | None,
    left_path: str,
    right_path: str,
    *,
    kind: str = "auto",
    target: str = "",
    exclude_dirs: tuple[Path, ...] = (),
) -> dict[str, Any]:
    """Resolve paired anchor lines across two files for ``GET /api/source/contract``."""
    kind_norm = (kind or "auto").strip().lower()
    if kind_norm not in _CONTRACT_KINDS:
        raise source.SourceError(
            "kind must be auto, call, jcl, data, or copy",
            code="bad_request",
            status=400,
        )
    left = _load_contract_side(repo, graph, left_path, "left", exclude_dirs)
    right = _load_contract_side(repo, graph, right_path, "right", exclude_dirs)
    target_upper = (target or "").strip().upper()
    resolved_kind = (
        _infer_contract_kind(left, right, target_upper)
        if kind_norm == "auto"
        else kind_norm
    )
    if resolved_kind == "jcl":
        sym, title, l_line, l_lbl, r_line, r_lbl = _resolve_jcl_contract(
            left, right, target_upper
        )
    elif resolved_kind == "data":
        sym, title, l_line, l_lbl, r_line, r_lbl = _resolve_data_contract(
            left, right, target_upper
        )
    elif resolved_kind == "copy":
        sym, title, l_line, l_lbl, r_line, r_lbl = _resolve_copy_contract(
            left, right, target_upper
        )
    else:
        sym, title, l_line, l_lbl, r_line, r_lbl = _resolve_call_contract(
            left, right, target_upper
        )
    summary = f"{left.name} L{l_line} ↔ {right.name} L{r_line} ({title})"
    return {
        "kind": resolved_kind,
        "title": title,
        "summary": summary,
        "target": sym,
        "left": {
            "path": left.path,
            "name": left.name,
            "language": left.language,
            "line": l_line,
            "label": l_lbl,
        },
        "right": {
            "path": right.path,
            "name": right.name,
            "language": right.language,
            "line": r_line,
            "label": r_lbl,
        },
    }
