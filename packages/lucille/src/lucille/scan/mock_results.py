"""The test status of each COBOL program, for ``test_status``.

``lu mock`` keeps a program's tests in ``.cut`` files (``PAYROLL.cut`` and
``PAYROLL.errors.cut`` both test PAYROLL: the name up to its first dot)
and each suite's last results beside it, in ``.lucille/<suite>.run.json``,
``.lucille/<suite>.mutation.json`` and ``.lucille/<suite>.inputs.json``
(what each result was computed from). The scan reads those files as they
are (it sits below ``lucille.mock`` and imports none of it), on every scan:
a test run changes them without changing any source.

One row per program that has a suite: ``suites``, ``cases`` (the
``TESTCASE`` lines), ``result`` (``failed`` when a saved run failed or
crashed a case, else ``stale`` when a saved run was of another version of
the program or suite, else ``not_run`` when a suite has no saved run, else
``passed``), ``passed`` / ``failed`` cases of the saved runs, ``ran_at``
(the latest run), ``mutation_score`` (the lowest saved one, 0 to 1) and
``suites_json`` (``[path, cases, result]`` per suite). A program with no
row has no tests.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from lucille.jcl import api as jcl_api
from lucille.scan.model import ScannedFile
from lucille.scan.nearest import nearest_files

logger = logging.getLogger(__name__)

SUITE_SUFFIX = ".cut"
ARTIFACT_DIRS = (".lucille", ".mockymock")
_SKIPPED_DIRS = frozenset({"node_modules", "__pycache__"})
_CASE = re.compile(r"^\s*TESTCASE\b", re.IGNORECASE | re.MULTILINE)
_ORDER = ("failed", "stale", "not_run", "passed")


def find_suites(repo_root: Path) -> list[Path]:
    """Every ``.cut`` file under *repo_root*, hidden directories skipped."""
    found: list[Path] = []
    for directory, subdirs, names in os.walk(repo_root):
        subdirs[:] = sorted(
            d for d in subdirs if not d.startswith(".") and d not in _SKIPPED_DIRS
        )
        found.extend(
            Path(directory, name)
            for name in sorted(names)
            if name.lower().endswith(SUITE_SUFFIX)
        )
    return found


def _file_stamp(path: Path) -> list[int] | None:
    try:
        info = path.stat()
    except OSError:
        return None
    return [info.st_mtime_ns, info.st_size]


def _stays_under(path: Path, home: Path) -> bool:
    try:
        return path.resolve(strict=True).is_relative_to(home)
    except (OSError, RuntimeError):
        return False


def _record_artifact_dir(
    root: Path,
    directory: Path,
    checked: set[Path],
    stamps: dict[str, list[int]],
) -> None:
    if directory in checked or not directory.is_dir():
        return
    checked.add(directory)
    stamps[directory.relative_to(root).as_posix() + "/"] = []
    for entry in sorted(directory.glob("*.json")):
        if entry.is_file() and (stamp := _file_stamp(entry)) is not None:
            stamps[entry.relative_to(root).as_posix()] = stamp


def _record_control_members(root: Path, stamps: dict[str, list[int]]) -> None:
    """Stamp every control-card member under *root* (``jcl_api.is_control_member``)
    whose resolved path stays inside *root*."""
    try:
        home = root.resolve()
    except (OSError, RuntimeError):
        return
    for directory, subdirs, names in os.walk(root):
        subdirs[:] = sorted(
            d for d in subdirs if not d.startswith(".") and d not in _SKIPPED_DIRS
        )
        for name in sorted(names):
            path = Path(directory, name)
            if not jcl_api.is_control_member(path) or not _stays_under(path, home):
                continue
            if (stamp := _file_stamp(path)) is not None:
                stamps[path.relative_to(root).as_posix()] = stamp


def auxiliary_stamps(root: Path) -> dict[str, list[int]]:
    """Snapshot of ``lucille.toml``, ``.cut`` suites, mock artifact
    directories/JSON files, and JCL control-card members under *root*
    (relative path -> ``[mtime_ns, size]``, or ``[]`` for an artifact
    directory's presence)."""
    stamps: dict[str, list[int]] = {}
    config = root / "lucille.toml"
    if config.is_file() and (stamp := _file_stamp(config)) is not None:
        stamps["lucille.toml"] = stamp
    checked: set[Path] = set()
    for directory in ARTIFACT_DIRS:
        _record_artifact_dir(root, root / directory, checked, stamps)
    for cut in find_suites(root):
        if (stamp := _file_stamp(cut)) is not None:
            stamps[cut.relative_to(root).as_posix()] = stamp
        for directory in ARTIFACT_DIRS:
            _record_artifact_dir(root, cut.parent / directory, checked, stamps)
    _record_control_members(root, stamps)
    return stamps


def _json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _artifact(cut: Path, kind: str) -> dict[str, Any]:
    for directory in ARTIFACT_DIRS:
        data = _json(cut.parent / directory / f"{cut.stem}.{kind}.json")
        if data:
            return data
    return {}


def suite_status(cut: Path, program_sha: str) -> dict[str, Any]:
    """One suite: its ``cases``, ``result``, ``passed``, ``failed``,
    ``ran_at`` and ``mutation_score`` (None without a saved one)."""
    try:
        data = cut.read_bytes()
    except OSError:
        data = b""
    cases = len(_CASE.findall(data.decode("utf-8", "replace")))
    out: dict[str, Any] = {
        "cases": cases,
        "result": "not_run",
        "passed": 0,
        "failed": 0,
        "ran_at": "",
        "mutation_score": None,
    }
    summary = _artifact(cut, "run").get("summary")
    stamps = _artifact(cut, "inputs")
    if isinstance(summary, dict):
        failed = int(summary.get("casesFailed", 0)) + int(
            summary.get("casesCrashed", 0)
        )
        ran = int(summary.get("testsRun", 0))
        found = stamps.get("run")
        stamp: dict[str, Any] = found if isinstance(found, dict) else {}
        current = stamp.get("program") in (None, program_sha) and stamp.get("cut") in (
            None,
            hashlib.sha256(data).hexdigest(),
        )
        out["failed"], out["passed"] = failed, max(ran - failed, 0)
        out["ran_at"] = str(stamp.get("written", ""))
        out["result"] = "failed" if failed else "passed" if current else "stale"
    score = _artifact(cut, "mutation").get("score")
    if isinstance(score, (int, float)):
        out["mutation_score"] = float(score)
    return out


def _programs(
    files: dict[int, tuple[str, str, str, str]],
) -> dict[str, dict[str, int]]:
    """Program name (and member name) -> path -> file id, COBOL only."""
    found: dict[str, dict[str, int]] = defaultdict(dict)
    for file_id, (path, language, kind, name) in files.items():
        if language == "cobol" and kind == "program":
            found[name.upper()][path] = file_id
            found[Path(path).stem.upper()][path] = file_id
    return found


def _row(file_id: int, suites: list[tuple[str, dict[str, Any]]]) -> tuple[Any, ...]:
    results = {s["result"] for _, s in suites}
    scores = [s["mutation_score"] for _, s in suites if s["mutation_score"] is not None]
    return (
        file_id,
        len(suites),
        sum(s["cases"] for _, s in suites),
        next(r for r in _ORDER if r in results),
        sum(s["passed"] for _, s in suites),
        sum(s["failed"] for _, s in suites),
        max(s["ran_at"] for _, s in suites),
        min(scores) if scores else None,
        json.dumps([[path, s["cases"], s["result"]] for path, s in suites]),
    )


def rows(
    repo_root: Path | None,
    files: dict[int, tuple[str, str, str, str]],
    scanned: list[ScannedFile],
) -> list[tuple[Any, ...]]:
    """The ``test_status`` rows of the programs in *files* (id -> path,
    language, kind, name) that have a suite under *repo_root*. A suite is
    its program's by name; among several programs of that name, the one
    nearest the suite."""
    if repo_root is None or not repo_root.is_dir():
        return []
    programs = _programs(files)
    sha = {f.path: f.sha256 for f in scanned}
    by_program: dict[int, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    for cut in find_suites(repo_root):
        candidates = programs.get(cut.name.split(".")[0].upper())
        if not candidates:
            continue
        rel = cut.relative_to(repo_root).as_posix()
        path = nearest_files(rel, sorted(candidates))[0][0]
        try:
            status = suite_status(cut, sha.get(path, ""))
        except (ValueError, TypeError):  # a results file of another shape
            logger.debug("test status failed for %s", rel, exc_info=True)
            continue
        by_program[candidates[path]].append((rel, status))
    return [_row(file_id, suites) for file_id, suites in sorted(by_program.items())]
