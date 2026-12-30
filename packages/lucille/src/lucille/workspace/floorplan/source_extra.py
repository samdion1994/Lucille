"""Workspace-wide source search and git diff helpers for ``lu floorplan serve``.

Provides the backends for ``GET /api/source/grep`` and ``GET /api/source/git``,
reusing :mod:`lucille.workspace.floorplan.source` for path normalization,
containment, secret denylisting, ``exclude_dirs`` enforcement, bounded regular-
file reads, binary/EBCDIC decoding, and line splitting.
"""

from __future__ import annotations

import logging
import re
import subprocess
import time
from pathlib import Path, PurePosixPath
from typing import Any

from lucille.core.lines import split_source_lines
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
    try:
        return subprocess.run(
            ["git", *args],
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


def read_source_git_diff(
    repo: Path,
    raw_path: str,
    *,
    base: str = "HEAD",
    exclude_dirs: tuple[Path, ...] = (),
) -> dict[str, Any]:
    """Return git diff gutter markers and hunks for one file (``GET /api/source/git``)."""
    rel_posix, _resolved = source.resolve_safe_path(
        repo, raw_path, exclude_dirs=exclude_dirs
    )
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
