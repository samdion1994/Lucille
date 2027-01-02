"""Lightweight workspace index for cross-file navigation in ``lu lsp``.

Maps uppercase member/program stems (COBOL programs, copybooks, JCL jobs/PROCs,
PL/I, HLASM) to files under the workspace root, honoring ``lucille.toml``
``copybook_path`` configuration.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from lucille.asm import api as asm_api
from lucille.cobol import api as cobol_api
from lucille.pl1 import api as pl1_api
from lucille.workspace.lsp.protocol import (
    SYM_FILE,
    lsp_location,
    lsp_range,
    path_to_uri,
    uri_to_path,
)

logger = logging.getLogger(__name__)

_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".lucille",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "dist",
        "build",
    }
)

_COBOL_PROG_SUFFIXES: frozenset[str] = frozenset(
    {s.lower() for s in cobol_api.SOURCE_SUFFIXES}
)
_COBOL_COPY_SUFFIXES: frozenset[str] = frozenset(
    {s.lower() for s in cobol_api.COPYBOOK_SUFFIXES}
)
_JCL_SUFFIXES: frozenset[str] = frozenset(
    {".jcl", ".proc", ".prc", ".cntl", ".job", ".jes"}
)
_PL1_SUFFIXES: frozenset[str] = frozenset(
    {s.lower() for s in pl1_api.SOURCE_SUFFIXES}
    | {s.lower() for s in pl1_api.MEMBER_SUFFIXES}
)
_ASM_SUFFIXES: frozenset[str] = frozenset(
    {s.lower() for s in asm_api.SOURCE_SUFFIXES}
    | {s.lower() for s in asm_api.MEMBER_SUFFIXES}
)
_ALL_INDEXED_SUFFIXES: frozenset[str] = (
    _COBOL_PROG_SUFFIXES
    | _COBOL_COPY_SUFFIXES
    | _JCL_SUFFIXES
    | _PL1_SUFFIXES
    | _ASM_SUFFIXES
)
_CONFIG_FILE_NAMES: frozenset[str] = frozenset(
    {name.lower() for name in cobol_api.CONFIG_FILE_NAMES}
)

_FILE_CHANGE_DELETED = 3


class WorkspaceIndex:
    """Fast stem-to-path index for workspace navigation and copybook resolution."""

    def __init__(
        self,
        root: Path | None = None,
        *,
        roots: Sequence[Path] | None = None,
    ) -> None:
        initial = _normalize_roots(root, roots)
        self.roots: list[Path] = initial
        self.project_config: cobol_api.ProjectConfig | None = None
        self._configured_copybook_dirs: list[Path] = []
        self._discovered_copybook_dirs: set[Path] = set()
        self._copybook_dirs: list[Path] = []
        self._programs: dict[str, list[Path]] = {}
        self._copybooks: dict[str, list[Path]] = {}
        self._procs: dict[str, list[Path]] = {}
        self._all_files: list[Path] = []
        self._all_files_set: set[Path] = set()
        self._dir_listing_cache: dict[Path, dict[str, Path]] = {}
        if self.roots:
            self.refresh()

    @property
    def root(self) -> Path | None:
        """Primary workspace root, or ``None`` if no root is configured."""
        return self.roots[0] if self.roots else None

    def set_root(self, root: Path | None) -> None:
        self.roots = [root.resolve()] if root is not None else []
        self.refresh()

    def set_roots(self, roots: Sequence[Path]) -> None:
        self.roots = _normalize_roots(None, roots)
        self.refresh()

    def copybook_paths(self, doc_path: Path | None = None) -> list[str]:
        """Return copybook search directories for *doc_path*, preserving config order."""
        dirs: list[str] = []
        seen: set[str] = set()
        for candidate in self._copybook_dirs:
            key = str(candidate)
            if key not in seen and candidate.is_dir():
                seen.add(key)
                dirs.append(key)
        if doc_path is not None and doc_path.parent.is_dir():
            parent = str(doc_path.parent)
            if parent not in seen:
                seen.add(parent)
                dirs.append(parent)
        return dirs

    def refresh(self) -> None:
        """Rebuild the file index from ``self.roots`` and ``lucille.toml``."""
        self._programs.clear()
        self._copybooks.clear()
        self._procs.clear()
        self._all_files.clear()
        self._all_files_set.clear()
        self._configured_copybook_dirs.clear()
        self._discovered_copybook_dirs.clear()
        self._copybook_dirs.clear()
        self._dir_listing_cache.clear()
        self.project_config = None
        for root in self.roots:
            if not root.is_dir():
                continue
            self._load_config(root)
            self._scan_tree(root)
        self._rebuild_copybook_dirs()

    def update_changes(self, changes: Sequence[Any]) -> bool:
        """Apply incremental ``workspace/didChangeWatchedFiles`` updates.

        Returns ``True`` if indexed files or configuration changed.
        """
        if not changes:
            return False
        parsed_changes: list[tuple[Path, int]] = []
        for change in changes:
            if not isinstance(change, dict):
                continue
            uri = change.get("uri")
            if not isinstance(uri, str):
                continue
            path = uri_to_path(uri)
            if path is None:
                continue
            if path.name.lower() in _CONFIG_FILE_NAMES:
                self.refresh()
                return True
            parsed_changes.append((path.resolve(), int(change.get("type", 2))))

        affected = False
        for path, change_type in parsed_changes:
            if self._apply_single_change(path, change_type):
                affected = True
        if affected:
            self._all_files.sort()
            self._rebuild_copybook_dirs()
        return affected

    def _apply_single_change(self, path: Path, change_type: int) -> bool:
        self._dir_listing_cache.pop(path.parent, None)
        suffix = path.suffix.lower()
        is_in_copybook_dir = path.parent in self._copybook_dirs
        if change_type == _FILE_CHANGE_DELETED or not path.is_file():
            removed = self._unregister_file(path)
            return removed or is_in_copybook_dir
        if suffix in _ALL_INDEXED_SUFFIXES:
            self._add_indexed_file(path, suffix)
            return True
        return is_in_copybook_dir

    def _load_config(self, root: Path) -> None:
        try:
            cfg = cobol_api.load_project_config(start_dir=root)
        except Exception as exc:
            logger.debug(
                "lucille.toml load failed under %s: %s", root, exc, exc_info=True
            )
            return
        if self.project_config is None:
            self.project_config = cfg
        for raw in cfg.copybook_path:
            p = Path(raw)
            resolved = p.resolve() if p.is_absolute() else (root / p).resolve()
            if resolved.is_dir() and resolved not in self._configured_copybook_dirs:
                self._configured_copybook_dirs.append(resolved)

    def _scan_tree(self, root: Path) -> None:
        for path in _iter_workspace_files(root):
            suffix = path.suffix.lower()
            if suffix not in _ALL_INDEXED_SUFFIXES:
                continue
            self._add_indexed_file(path, suffix)

    def _add_indexed_file(self, path: Path, suffix: str) -> None:
        if path in self._all_files_set:
            return
        self._all_files_set.add(path)
        self._all_files.append(path)
        stem = path.stem.upper()
        if suffix in _COBOL_COPY_SUFFIXES:
            self._copybooks.setdefault(stem, []).append(path)
            self._discovered_copybook_dirs.add(path.parent)
        if (
            suffix in _COBOL_PROG_SUFFIXES
            or suffix in _PL1_SUFFIXES
            or suffix in _ASM_SUFFIXES
        ):
            self._programs.setdefault(stem, []).append(path)
        if suffix in _JCL_SUFFIXES:
            self._procs.setdefault(stem, []).append(path)

    def _unregister_file(self, path: Path) -> bool:
        if path not in self._all_files_set:
            return False
        self._all_files_set.discard(path)
        self._all_files = [p for p in self._all_files if p != path]
        stem = path.stem.upper()
        for table in (self._copybooks, self._programs, self._procs):
            entries = table.get(stem)
            if entries is not None:
                remaining = [p for p in entries if p != path]
                if remaining:
                    table[stem] = remaining
                else:
                    table.pop(stem, None)
        self._discovered_copybook_dirs = {
            p.parent for paths in self._copybooks.values() for p in paths
        }
        return True

    def _rebuild_copybook_dirs(self) -> None:
        configured_set = set(self._configured_copybook_dirs)
        discovered_rest = sorted(self._discovered_copybook_dirs - configured_set)
        self._copybook_dirs = [*self._configured_copybook_dirs, *discovered_rest]

    def resolve_copybook(
        self, member: str, from_path: Path | None = None
    ) -> Path | None:
        """Find a copybook file matching *member* (case-insensitive)."""
        key = member.strip().strip("'\"").upper()
        if not key:
            return None
        matches = self._copybooks.get(key)
        if matches:
            return _preferred_copybook_path(
                matches, self._configured_copybook_dirs, from_path
            )
        # Cached lookup in copybook directories for extensionless / non-standard members.
        for directory in self._copybook_dirs:
            listing = self._cached_dir_listing(directory)
            hit = listing.get(key)
            if hit is not None and hit.is_file():
                return hit
        return None

    def _cached_dir_listing(self, directory: Path) -> dict[str, Path]:
        cached = self._dir_listing_cache.get(directory)
        if cached is not None:
            return cached
        mapping: dict[str, Path] = {}
        for child in sorted(_safe_iterdir(directory)):
            if not child.is_file():
                continue
            mapping.setdefault(child.name.upper(), child)
            mapping.setdefault(child.stem.upper(), child)
        self._dir_listing_cache[directory] = mapping
        return mapping

    def resolve_program(self, name: str, from_path: Path | None = None) -> Path | None:
        """Find a COBOL/PL/I/HLASM program matching *name*."""
        key = name.strip().strip("'\"").upper()
        if not key:
            return None
        matches = self._programs.get(key)
        if matches:
            return _closest_path(matches, from_path)
        return None

    def resolve_proc(self, name: str, from_path: Path | None = None) -> Path | None:
        """Find a JCL PROC or JCL member matching *name*."""
        key = name.strip().strip("'\"").upper()
        if not key:
            return None
        matches = self._procs.get(key)
        if matches:
            return _closest_path(matches, from_path)
        return None

    def search_symbols(self, query: str, limit: int = 100) -> list[dict[str, Any]]:
        """Return LSP ``SymbolInformation`` entries matching *query* across workspace files."""
        needle = query.strip().upper()
        results: list[dict[str, Any]] = []
        for path in self._all_files:
            if (
                needle
                and needle not in path.stem.upper()
                and needle not in path.name.upper()
            ):
                continue
            container = self._container_name(path)
            results.append(
                {
                    "name": path.stem,
                    "kind": SYM_FILE,
                    "location": lsp_location(path_to_uri(path), lsp_range(0, 0, 0, 0)),
                    "containerName": container if container != "." else "",
                }
            )
            if len(results) >= limit:
                break
        return results

    def _container_name(self, path: Path) -> str:
        for root in self.roots:
            try:
                return str(path.parent.relative_to(root))
            except ValueError:
                continue
        return path.parent.name


def _normalize_roots(root: Path | None, roots: Sequence[Path] | None) -> list[Path]:
    raw = list(roots) if roots is not None else ([root] if root is not None else [])
    seen: set[Path] = set()
    out: list[Path] = []
    for item in raw:
        resolved = item.resolve()
        if resolved not in seen:
            seen.add(resolved)
            out.append(resolved)
    return out


def _preferred_copybook_path(
    candidates: list[Path],
    configured_dirs: list[Path],
    origin: Path | None,
) -> Path:
    if configured_dirs and len(candidates) > 1:
        rank = {d: idx for idx, d in enumerate(configured_dirs)}
        configured_hits = [p for p in candidates if p.parent in rank]
        if configured_hits:
            return min(configured_hits, key=lambda p: rank[p.parent])
    return _closest_path(candidates, origin)


def _dir_identity(directory: Path) -> tuple[int, int] | None:
    try:
        st = directory.stat()
    except OSError as exc:
        logger.debug("Cannot stat directory %s: %s", directory, exc)
        return None
    return (st.st_dev, st.st_ino)


def _iter_workspace_files(root: Path) -> list[Path]:
    found: list[Path] = []
    visited: set[tuple[int, int]] = set()
    root_id = _dir_identity(root)
    if root_id is not None:
        visited.add(root_id)
    stack: list[Path] = [root]
    while stack:
        current = stack.pop()
        for entry in _safe_iterdir(current):
            if entry.is_dir():
                if entry.name in _SKIP_DIRS or entry.name.startswith("."):
                    continue
                ident = _dir_identity(entry)
                if ident is None or ident in visited:
                    continue
                visited.add(ident)
                stack.append(entry)
            elif entry.is_file():
                found.append(entry.resolve())
    found.sort()
    return found


def _safe_iterdir(directory: Path) -> list[Path]:
    try:
        return list(directory.iterdir())
    except OSError as exc:
        logger.debug("Cannot read directory %s: %s", directory, exc)
        return []


def _closest_path(candidates: list[Path], origin: Path | None) -> Path:
    if len(candidates) == 1 or origin is None:
        return candidates[0]
    origin_parts = origin.parent.parts
    return max(
        candidates,
        key=lambda p: _common_prefix_len(p.parent.parts, origin_parts),
    )


def _common_prefix_len(a: tuple[str, ...], b: tuple[str, ...]) -> int:
    count = 0
    for left, right in zip(a, b, strict=False):
        if left != right:
            break
        count += 1
    return count
