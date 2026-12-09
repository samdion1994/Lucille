"""`lu mock clean`: remove the reports and saved results lu mock wrote."""

from __future__ import annotations

import argparse
import os
import shutil
from pathlib import Path
from typing import Any

from lucille.core.exit_codes import FINDINGS, OK

#: Dependency/build folders `clean` never walks into, as the dashboard.
_CLEAN_SKIPPED_DIRS = frozenset(
    {"node_modules", "__pycache__", "venv", ".venv", ".git", "build", "dist"}
)


def _clean_candidates(target: Path, include_journal: bool) -> list[Path]:
    """Every artifact `clean` would remove under `target` (a `.cut`, a
    program, or a directory): `.lucille/` contents, plus files the
    pre-#353 layout left next to a program or suite."""
    from lucille.mock.project.discovery import COBOL_SOURCE_EXTENSIONS
    from lucille.mock.report.artifacts import (
        ARTIFACT_DIR,
        KINDS,
        legacy_paths,
        suite_artifacts,
    )

    if target.is_file():
        if target.suffix == ".cut":
            return suite_artifacts(target, None, include_journal=include_journal)
        # A program: every suite named after it, plus its old report files.
        found: list[Path] = []
        for cut in sorted(target.parent.glob(f"{target.stem}*.cut")):
            if cut.stem == target.stem or cut.stem.startswith(f"{target.stem}."):
                found += suite_artifacts(cut, None, include_journal=include_journal)
        found += [
            p
            for p in legacy_paths(target, target.with_suffix(".cut"))[1:]
            if p.is_file()
        ]
        return sorted(set(found))
    found = []
    journal_suffix = "." + KINDS["journal"]
    kinds = tuple("." + kind for kind in KINDS.values())
    for dirpath, dirnames, filenames in os.walk(target):
        current = Path(dirpath)
        if current.name == ARTIFACT_DIR:
            # Only lu mock's own files: the checkout root's .lucille/ also
            # holds the scan database, the floorplan map, docs and test data
            # (lucille.core.workdir), which are not clean's to remove.
            dirnames[:] = []
            found += [
                current / name
                for name in filenames
                if name.endswith(kinds)
                and (include_journal or not name.endswith(journal_suffix))
            ]
            continue
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in _CLEAN_SKIPPED_DIRS
            and (not d.startswith(".") or d == ARTIFACT_DIR)
        )
        stems = {
            Path(name).stem
            for name in filenames
            if name.endswith(".cut") or name.endswith(COBOL_SOURCE_EXTENSIONS)
        }
        for name in filenames:
            for suffix in (".report.html", ".report.json", ".mutation.json") + (
                (".journal.jsonl",) if include_journal else ()
            ):
                if name.endswith(suffix) and name[: -len(suffix)] in stems:
                    found.append(current / name)
    return sorted(found)


def _cmd_clean(args: argparse.Namespace) -> int:
    """Remove the reports and saved results lu mock wrote (issue #353).
    Journals are the assistant's own record, not something a command can
    recompute, so they stay unless --all."""
    target = Path(args.target) if args.target else Path.cwd()
    if not target.exists():
        print(f"lu mock clean: {target} does not exist")
        return FINDINGS
    candidates = _clean_candidates(target, include_journal=args.all)
    staged = _clean_staged_aliases(target, getattr(args, "_config", None))
    cached_count, cache_failed = _clean_binary_cache(
        bool(args.all or getattr(args, "cache", False)), args.dry_run
    )
    if not candidates and not staged and not cached_count and not cache_failed:
        print("lu mock clean: nothing to remove")
        return OK
    failed = _remove_staged_aliases(staged, args.dry_run) + cache_failed
    for path in candidates:
        if args.dry_run:
            print(f"would remove {path}")
            continue
        try:
            path.unlink()
        except OSError as exc:
            print(f"lu mock clean: could not remove {path}: {exc}")
            failed += 1
            continue
        print(f"removed {path}")
        parent = path.parent
        if parent.name in (".lucille", ".mockymock"):
            try:
                parent.rmdir()  # only succeeds once it is empty
            except OSError:
                pass
    verb = "would remove" if args.dry_run else "removed"
    removed_count = len(candidates) + len(staged) + cached_count + cache_failed
    summary = f"{removed_count - failed} file(s)"
    if staged:
        summary += f", {len(staged)} of them folder(s) of staged copybook copies"
    print(f"lu mock clean: {verb} {summary}")
    return FINDINGS if failed else OK


def _clean_staged_aliases(target: Path, config: Any) -> list[Path]:
    """The copybook-alias staging directories (project/copybook_aliases.py)
    built from files under `target` (a program or `.cut`: its folder), or
    under the config's copybook_path and copybook_aliases: copies of
    renamed copybooks in the system temp folder that outlive every run."""
    from lucille.mock.project.copybook_aliases import staged_directories_for

    roots = [target if target.is_dir() else target.parent]
    if config is not None:
        roots += [Path(entry) for entry in config.copybook_path]
        roots += [Path(entry) for entry in config.copybook_aliases.values()]
    return staged_directories_for(roots)


def _remove_staged_aliases(staged: list[Path], dry_run: bool) -> int:
    """Remove each staging directory and its manifest; the failure count."""
    from lucille.mock.project.copybook_aliases import manifest_path

    failed = 0
    for directory in staged:
        if dry_run:
            print(f"would remove {directory}")
            continue
        try:
            shutil.rmtree(directory)
            manifest_path(directory).unlink(missing_ok=True)
        except OSError as exc:
            print(f"lu mock clean: could not remove {directory}: {exc}")
            failed += 1
            continue
        print(f"removed {directory}")
    return failed


def _clean_binary_cache(clear_cache: bool, dry_run: bool) -> tuple[int, int]:
    """Clear the compiled-binary cache: (slots removed, slots that could
    not be removed). A slot still there is reported and makes `clean`
    exit with findings; it is not counted as removed."""
    if not clear_cache:
        return 0, 0
    from lucille.mock.runtime.binary_cache import clear_binary_cache, resolve_cache_dir

    cache_dir = resolve_cache_dir()
    if not cache_dir.is_dir():
        return 0, 0
    slots = [p for p in sorted(cache_dir.iterdir()) if p.is_dir()]
    if dry_run:
        for slot in slots:
            print(f"would remove {slot}")
        return len(slots), 0
    removed, failed = clear_binary_cache(cache_dir)
    if removed:
        print(f"removed {removed} cached compiled binary slot(s) from {cache_dir}")
    for slot in failed:
        print(f"lu mock clean: could not remove {slot}")
    return removed, len(failed)


def register_clean(
    subparsers: argparse._SubParsersAction[Any],
) -> None:
    """Add `lu mock clean` to the top-level parser."""
    clean_parser = subparsers.add_parser(
        "clean",
        help=(
            "Remove the reports and saved run/mutation results lu mock "
            "wrote (the .lucille/ folders); journals are kept unless --all"
        ),
    )
    clean_parser.add_argument(
        "target",
        nargs="?",
        help=(
            "A .cut (that suite), a program (all its suites) or a directory "
            "(everything under it); default: the current directory"
        ),
    )
    clean_parser.add_argument(
        "--all",
        action="store_true",
        help="Also remove the assistant journals and compiled-binary cache",
    )
    clean_parser.add_argument(
        "--cache",
        action="store_true",
        help="Also clear the compiled GnuCOBOL binary cache",
    )
    clean_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List what would be removed without removing it",
    )
    clean_parser.set_defaults(func=_cmd_clean)
