#!/usr/bin/env python3
"""OKF staleness checker: keeps each language's ``.okf/<lang>/`` bundle in step
with the source it describes.

One checker serves every language. The per-language maps live in
``tools/okf_maps/<lang>.py``; each says which ``.okf`` pages cover which
source prefixes, and how a change is matched:

* ``MATCH = "all"`` (cobol, pl1, asm): every matching prefix contributes, and
  each matched page must change with the source.
* ``MATCH = "first"`` (jcl, defs, mock, scan, workspace, cli): the first matching prefix wins, and the change is
  covered when ANY of its pages changes with it.

A bundle's ``log.md`` and ``history/`` are archives of what *was* true: a
dated entry there no longer satisfies the hook (that is how topic pages
drifted while it stayed green), so every map's ``OKF_LOG`` is ``None``.

Touching the right file is all this can check. Whether what a page says is
still true is ``tools/okf_check.py``'s job (run by the same hook).

Modes
-----
  (no args)      Claude Code PostToolUse hook: read tool JSON from stdin and
                 print a one-line reminder when no covering OKF page was touched.
  --mode=git     Git pre-commit hook: check staged files and exit 1 when an
                 OKF-covered source changed without a covering OKF update.
  --mode=diff REF  The same over the files changed between REF and HEAD
                 (CI runs it on a pull request's merge commit with HEAD^1).

Every path here is relative to the package root (``packages/lucille``); the
git root above it is translated away.
"""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
LANGUAGES = (
    "jcl",
    "cobol",
    "pl1",
    "asm",
    "defs",
    "core",
    "mock",
    "scan",
    "workspace",
    "cli",
)

if str(PACKAGE_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT / "tools"))


def load_map(lang: str) -> ModuleType:
    """The ``tools/okf_maps/<lang>.py`` module (OKF_MAP, MATCH, OKF_LOG)."""
    return importlib.import_module(f"okf_maps.{lang}")


def _language_of(rel_path: str) -> str | None:
    """The language whose map covers *rel_path* (or whose bundle holds it)."""
    for lang in LANGUAGES:
        if rel_path.startswith(f".okf/{lang}/"):
            return lang
        for prefix, _ in load_map(lang).OKF_MAP:
            if rel_path.startswith(prefix) or rel_path == prefix.rstrip("/"):
                return lang
    return None


_NON_SOURCE_DOCS = frozenset({"AGENTS.md", "CLAUDE.md", "README.md"})


def get_okf_files(rel_path: str) -> list[str]:
    """Pages that cover *rel_path* (empty when it is not OKF-covered).

    With ``MATCH = "first"`` a map's ``OKF_LOG``, if set, is appended as an
    alternative; every map sets it to ``None`` (the logs are closed archives).
    """
    if Path(rel_path).name in _NON_SOURCE_DOCS:
        return []
    lang = _language_of(rel_path)
    if lang is None:
        return []
    okf = load_map(lang)
    result: list[str] = []
    for prefix, pages in okf.OKF_MAP:
        if rel_path.startswith(prefix) or rel_path == prefix.rstrip("/"):
            if okf.MATCH == "first":
                return [*pages, *([okf.OKF_LOG] if okf.OKF_LOG else [])]
            result.extend(p for p in pages if p not in result)
    return result


def is_okf_path(rel_path: str) -> bool:
    """True for a page of any language's OKF bundle."""
    return rel_path.startswith(".okf/")


def missing_updates(rel_path: str, touched: set[str]) -> list[str]:
    """Pages still owed for a change to *rel_path*, given the *touched* paths.

    Returns ``[]`` when the change is covered. For ``MATCH = "first"`` maps a
    single entry (the first page) names what to update.
    """
    if is_okf_path(rel_path):
        return []
    pages = get_okf_files(rel_path)
    if not pages:
        return []
    lang = _language_of(rel_path)
    assert lang is not None
    if load_map(lang).MATCH == "first":
        return [] if any(p in touched for p in pages) else [pages[0]]
    return [p for p in pages if p not in touched]


class GitError(RuntimeError):
    """git could not answer (an unknown ref, not a repository)."""


def _git(args: list[str], cwd: Path, *, strict: bool = False) -> str:
    """git's output; with *strict*, a failing git raises :class:`GitError`
    instead of reading as "nothing changed"."""
    r = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=False
    )
    if strict and r.returncode != 0:
        detail = r.stderr.strip() or f"exit {r.returncode}"
        raise GitError(f"git {' '.join(args)} failed: {detail}")
    return r.stdout.strip()


def _package_prefix(git_root: Path) -> str:
    """``packages/lucille/`` as seen from the git root ('' when they coincide)."""
    try:
        rel = PACKAGE_ROOT.relative_to(git_root).as_posix()
    except ValueError:
        return ""
    return "" if rel == "." else rel + "/"


def _to_package_paths(paths: list[str], prefix: str) -> set[str]:
    return {p[len(prefix) :] for p in paths if p.startswith(prefix)}


def _git_mode(git_root: Path, base: str | None = None) -> int:
    """Check the staged files, or with *base* the files changed between
    *base* and HEAD (CI: ``--mode=diff HEAD^1`` on a pull request's merge
    commit)."""
    prefix = _package_prefix(git_root)
    command = ["diff", "--name-only", base, "HEAD"] if base else []
    try:
        # a REF git cannot resolve (a shallow clone without HEAD^1) must
        # fail the check, not pass it as "no files changed"
        listed = _git(
            command or ["diff", "--cached", "--name-only"], git_root, strict=True
        )
    except GitError as exc:
        print(f"OKF staleness check could not list the changed files: {exc}")
        return 2
    staged = _to_package_paths(listed.splitlines(), prefix)
    needs_update: dict[str, set[str]] = {}
    for src in sorted(staged):
        for page in missing_updates(src, staged):
            needs_update.setdefault(page, set()).add(src)
    if not needs_update:
        return 0

    print("OKF staleness warning -- update these pages before committing:")
    for page in sorted(needs_update):
        triggers = ", ".join(sorted(needs_update[page]))
        lang = _language_of(page)
        log = load_map(lang).OKF_LOG if lang else None
        alt = f" (or {log})" if log else ""
        print(f"  {page}{alt}  (changed by: {triggers})")
    print()
    print("To bypass: git commit --no-verify")
    return 1


def _modified(git_root: Path, prefix: str) -> set[str]:
    lines = _git(["status", "--porcelain"], git_root).splitlines()
    return _to_package_paths([line[3:].strip() for line in lines], prefix)


def _claude_mode(git_root: Path) -> int:
    try:
        data = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return 0
    file_path = (data.get("tool_input") or {}).get("file_path", "")
    if not file_path:
        return 0
    try:
        rel = Path(file_path).resolve().relative_to(PACKAGE_ROOT).as_posix()
    except ValueError:
        return 0

    for page in missing_updates(rel, _modified(git_root, _package_prefix(git_root))):
        lang = _language_of(page)
        log = load_map(lang).OKF_LOG if lang else None
        alt = f" or {log}" if log else ""
        print(f"[OKF] {rel} -- consider updating {page}{alt}")
    return 0


def main() -> int:
    """Entry point for both hook modes."""
    out = _git(["rev-parse", "--show-toplevel"], PACKAGE_ROOT)
    if not out:
        return 0
    git_root = Path(out).resolve()
    if "--mode=git" in sys.argv:
        return _git_mode(git_root)
    if "--mode=diff" in sys.argv:
        at = sys.argv.index("--mode=diff")
        base = sys.argv[at + 1] if at + 1 < len(sys.argv) else "HEAD^1"
        return _git_mode(git_root, base)
    return _claude_mode(git_root)


if __name__ == "__main__":
    sys.exit(main())
