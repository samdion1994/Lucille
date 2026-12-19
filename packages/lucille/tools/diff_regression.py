#!/usr/bin/env python3
"""Differential and regression testing tool for Lucille.

Captures deterministic, normalized JSON snapshots of Lucille's public parsers,
analyzers (COBOL, JCL, PL/I, HLASM, definitions), and ``lu scan`` over a corpus
directory, and compares snapshots against each other or against a live run.

Designed to plug directly into ``git bisect run``:

* ``snapshot``     run parsers/analyzers (and optionally ``lu scan``) over a
                   corpus and write a sorted, normalized JSON baseline;
* ``compare``      diff a baseline snapshot against another snapshot or a live
                   corpus run (exit 0 identical, 1 diff/regression, 2 error);
* ``bisect-check`` compare a live corpus run against a saved baseline using
                   ``git bisect run`` exit codes (0 good, 1 bad, 125 skip).

Usage::

    python tools/diff_regression.py snapshot examples/jcl -o baseline.json
    python tools/diff_regression.py compare baseline.json --corpus examples/jcl
    python tools/diff_regression.py compare old.json --candidate new.json --json
    git bisect run python tools/diff_regression.py bisect-check baseline.json examples/jcl
"""

from __future__ import annotations

import argparse
import dataclasses
import enum
import json
import logging
import math
import re
import sqlite3
import sys
import tempfile
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
SUPPORTED_LANGUAGES: tuple[str, ...] = ("asm", "cobol", "defs", "jcl", "pl1")

#: Exit codes following ``git bisect run`` conventions.
EXIT_OK = 0
EXIT_DIFF = 1
EXIT_ERROR = 2
EXIT_BISECT_SKIP = 125

#: Dictionary keys stripped during normalization because they vary across runs.
DEFAULT_VOLATILE_KEYS: frozenset[str] = frozenset(
    {
        "created_at",
        "db_path",
        "duration",
        "duration_ms",
        "elapsed",
        "elapsed_ms",
        "finished_at",
        "mtime",
        "run_id",
        "started_at",
        "temp_dir",
        "timestamp",
        "updated_at",
        "wall_time",
    }
)

_ISO_TIMESTAMP_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
)
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_TMP_SUBDIR_RE = re.compile(
    r"(?:/tmp|/private/tmp|/var/folders/[^\s\"',;)]+)/[A-Za-z0-9_.-]+"
)


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------


def _path_variants(path: Path) -> list[str]:
    """Return raw and resolved string variants of *path*, longest first."""
    candidates: set[str] = set()
    for p in (path, path.resolve()):
        posix = p.as_posix().rstrip("/")
        native = str(p).rstrip("/\\")
        if posix:
            candidates.add(posix)
        if native:
            candidates.add(native)
    return sorted(candidates, key=len, reverse=True)


def normalize_path(
    raw: str,
    *,
    root: Path | None = None,
    temp_dirs: Sequence[Path] = (),
) -> str:
    """Normalize a filesystem path to a stable relative POSIX string."""
    text = raw.replace("\\", "/")
    for tmp in temp_dirs:
        for variant in _path_variants(tmp):
            v_posix = variant.replace("\\", "/")
            if text == v_posix:
                return "<TEMP>"
            if text.startswith(v_posix + "/"):
                return "<TEMP>/" + text[len(v_posix) + 1 :]
    if root is not None:
        for variant in _path_variants(root):
            v_posix = variant.replace("\\", "/")
            if text == v_posix:
                return "."
            if text.startswith(v_posix + "/"):
                return text[len(v_posix) + 1 :]
    sys_tmp = Path(tempfile.gettempdir()).resolve().as_posix().rstrip("/")
    if text == sys_tmp or text.startswith(sys_tmp + "/"):
        return _TMP_SUBDIR_RE.sub("<TEMP>", text)
    while text.startswith("./"):
        text = text[2:]
    return text


def normalize_text(
    text: str,
    *,
    root: Path | None = None,
    temp_dirs: Sequence[Path] = (),
) -> str:
    """Scrub absolute paths, temp directories, timestamps, and UUIDs from text."""
    result = text
    for tmp in temp_dirs:
        for variant in _path_variants(tmp):
            result = result.replace(variant, "<TEMP>")
            result = result.replace(variant.replace("\\", "/"), "<TEMP>")
    if root is not None:
        for variant in _path_variants(root):
            v_posix = variant.replace("\\", "/")
            result = result.replace(variant + "/", "")
            result = result.replace(variant + "\\", "")
            result = result.replace(v_posix + "/", "")
            result = result.replace(variant, "<ROOT>")
            result = result.replace(v_posix, "<ROOT>")
    result = _TMP_SUBDIR_RE.sub("<TEMP>", result)
    result = _ISO_TIMESTAMP_RE.sub("<TIMESTAMP>", result)
    result = _UUID_RE.sub("<UUID>", result)
    return result


def normalize_value(
    value: Any,
    *,
    root: Path | None = None,
    temp_dirs: Sequence[Path] = (),
    volatile_keys: frozenset[str] = DEFAULT_VOLATILE_KEYS,
) -> Any:
    """Recursively normalize a JSON-like structure into deterministic form."""
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return str(value)
        return round(value, 6)
    if isinstance(value, enum.Enum):
        return normalize_value(
            value.value,
            root=root,
            temp_dirs=temp_dirs,
            volatile_keys=volatile_keys,
        )
    if isinstance(value, Path):
        return normalize_path(str(value), root=root, temp_dirs=temp_dirs)
    if isinstance(value, str):
        return normalize_text(value, root=root, temp_dirs=temp_dirs)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return normalize_value(
            dataclasses.asdict(value),
            root=root,
            temp_dirs=temp_dirs,
            volatile_keys=volatile_keys,
        )
    if isinstance(value, Mapping):
        return _normalize_mapping(
            value, root=root, temp_dirs=temp_dirs, volatile_keys=volatile_keys
        )
    if isinstance(value, list | tuple):
        return [
            normalize_value(
                item,
                root=root,
                temp_dirs=temp_dirs,
                volatile_keys=volatile_keys,
            )
            for item in value
        ]
    if isinstance(value, set | frozenset):
        items = [
            normalize_value(
                item,
                root=root,
                temp_dirs=temp_dirs,
                volatile_keys=volatile_keys,
            )
            for item in value
        ]
        return sorted(items, key=_canonical_key)
    return normalize_text(str(value), root=root, temp_dirs=temp_dirs)


def _normalize_mapping(
    mapping: Mapping[Any, Any],
    *,
    root: Path | None,
    temp_dirs: Sequence[Path],
    volatile_keys: frozenset[str],
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in sorted(mapping, key=str):
        key_str = str(key)
        if key_str in volatile_keys:
            continue
        out[key_str] = normalize_value(
            mapping[key],
            root=root,
            temp_dirs=temp_dirs,
            volatile_keys=volatile_keys,
        )
    return out


def _canonical_key(item: Any) -> str:
    """Deterministic sort key for arbitrary normalized JSON values."""
    return json.dumps(item, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def dumps_deterministic(data: Any) -> str:
    """Serialize *data* to deterministic, sorted, pretty-printed JSON."""
    return json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


# ---------------------------------------------------------------------------
# Per-language extraction via Lucille public APIs
# ---------------------------------------------------------------------------


def _read_source(path: Path) -> str:
    from lucille.core.source_io import decode_source

    return decode_source(path.read_bytes())


def _extract_error_record(err: Any) -> dict[str, Any]:
    line = getattr(err, "line_number", None)
    if line is None:
        line = getattr(err, "line", None)
    column = getattr(err, "column", None)
    code = getattr(err, "code", None) or getattr(err, "error_code", None)
    message = getattr(err, "message", None)
    if message is None:
        message = str(err)
    record: dict[str, Any] = {"message": str(message)}
    if line is not None:
        record["line"] = line
    if column is not None:
        record["column"] = column
    if code is not None:
        record["code"] = str(code)
    return record


def _analyze_cobol(text: str, rel: str, kind: str) -> dict[str, Any]:
    if kind != "program":
        return {
            "language": "cobol",
            "kind": kind,
            "skipped": True,
            "metrics": {"line_count": len(text.splitlines())},
        }
    import lucille.cobol as cobol

    result = cobol.parse_cobol(
        text,
        filename=rel,
        error_recovery=cobol.ErrorRecoveryMode.COLLECT_ALL,
    )
    if isinstance(result, tuple):
        result = result[0]
    parse_errors = sorted(
        (_extract_error_record(e) for e in result.errors),
        key=_canonical_key,
    )
    findings: list[dict[str, Any]] = []
    metrics: dict[str, Any] = {}
    symbols: dict[str, Any] = {}
    if result.ast is not None:
        lint_dict = cobol.LintAnalyzer().analyze(result.ast).to_dict()
        raw_findings = lint_dict.get("findings", [])
        findings = sorted(
            (_compact_cobol_finding(f) for f in raw_findings),
            key=_canonical_key,
        )
        comp_dict = cobol.ComplexityAnalyzer().analyze(result.ast).to_dict()
        metrics = dict(comp_dict.get("summary", {}))
        procedures = [
            {
                "name": p.get("name"),
                "type": p.get("type"),
                "cyclomatic_complexity": p.get("cyclomatic_complexity"),
                "statement_count": p.get("statement_count"),
            }
            for p in comp_dict.get("procedures", [])
        ]
        symbols = {
            "program_name": comp_dict.get("program_name")
            or getattr(result.ast, "program_name", None),
            "procedures": sorted(procedures, key=_canonical_key),
        }
    return {
        "language": "cobol",
        "kind": kind,
        "success": bool(result.success),
        "parse_errors": parse_errors,
        "findings": findings,
        "metrics": metrics,
        "symbols": symbols,
    }


def _compact_cobol_finding(finding: Mapping[str, Any]) -> dict[str, Any]:
    loc = finding.get("location") or {}
    return {
        "rule": finding.get("rule"),
        "severity": finding.get("severity"),
        "line": loc.get("line") if isinstance(loc, Mapping) else None,
        "column": loc.get("column") if isinstance(loc, Mapping) else None,
        "symbol": finding.get("symbol"),
        "message": finding.get("message"),
    }


def _analyze_jcl(text: str, path: Path, kind: str) -> dict[str, Any]:
    import lucille.jcl as jcl

    job, skipped = jcl.parse_jcl_recovering(text, proc_base_path=path.parent)
    parse_errors = sorted(
        (_extract_error_record(s) for s in skipped),
        key=_canonical_key,
    )
    findings = sorted(
        (
            {
                "code": getattr(v, "error_code", None),
                "severity": getattr(v.severity, "value", str(v.severity)),
                "line": getattr(v, "line_number", None),
                "message": getattr(v, "message", str(v)),
            }
            for v in jcl.lint_job(job)
        ),
        key=_canonical_key,
    )
    metrics = dataclasses.asdict(jcl.compute_metrics(job))
    steps = [
        {
            "name": step.name,
            "program": step.program,
            "procedure": step.procedure,
        }
        for step in jcl.iter_execution_steps(job.steps)
    ]
    symbols = {
        "job_name": job.name,
        "steps": steps,
        "procedures": sorted(p.name for p in getattr(job, "procedures", []) if p.name),
    }
    return {
        "language": "jcl",
        "kind": kind,
        "success": len(parse_errors) == 0,
        "parse_errors": parse_errors,
        "findings": findings,
        "metrics": metrics,
        "symbols": symbols,
    }


def _analyze_pl1(text: str, rel: str, kind: str) -> dict[str, Any]:
    if kind != "program":
        return {
            "language": "pl1",
            "kind": kind,
            "skipped": True,
            "metrics": {"line_count": len(text.splitlines())},
        }
    import lucille.pl1 as pl1

    result = pl1.parse_pl1(
        text,
        filename=rel,
        error_recovery=pl1.ErrorRecoveryMode.COLLECT_ALL,
    )
    parse_errors = sorted(
        (_extract_error_record(e) for e in result.errors),
        key=_canonical_key,
    )
    symbols: dict[str, Any] = {}
    metrics: dict[str, Any] = {}
    if result.ast is not None:
        ast_dict = result.ast.to_dict()
        symbols = {
            "program_name": ast_dict.get("program_name"),
            "procedures": sorted(
                p.get("name", "") for p in ast_dict.get("procedures", [])
            ),
            "entry_points": sorted(ast_dict.get("entry_points", [])),
            "call_targets": sorted(ast_dict.get("call_targets", [])),
            "dependencies": sorted(ast_dict.get("dependencies", [])),
        }
        metrics = dict(ast_dict.get("statistics", {}))
    return {
        "language": "pl1",
        "kind": kind,
        "success": bool(result.success),
        "parse_errors": parse_errors,
        "findings": [],
        "metrics": metrics,
        "symbols": symbols,
    }


def _analyze_asm(text: str, rel: str, kind: str) -> dict[str, Any]:
    if kind != "program":
        return {
            "language": "asm",
            "kind": kind,
            "skipped": True,
            "metrics": {"line_count": len(text.splitlines())},
        }
    import lucille.asm as asm

    result = asm.parse_hlasm(
        text,
        filename=rel,
        recovery_mode=asm.ErrorRecoveryMode.COLLECT_ALL,
    )
    parse_errors = sorted(
        (_extract_error_record(e) for e in result.errors),
        key=_canonical_key,
    )
    symbols: dict[str, Any] = {}
    metrics: dict[str, Any] = {}
    if result.ast is not None:
        ast_dict = result.ast.to_dict()
        deps = [
            {
                "dep_type": d.get("dep_type"),
                "target": d.get("target"),
                "command": d.get("command"),
            }
            for d in ast_dict.get("dependencies", [])
        ]
        symbols = {
            "program_name": ast_dict.get("program_name"),
            "csects": sorted(ast_dict.get("csects", [])),
            "dsects": sorted(ast_dict.get("dsects", [])),
            "dependencies": sorted(deps, key=_canonical_key),
        }
        metrics = {
            "children_count": ast_dict.get("children_count", 0),
            "dependency_count": len(deps),
            "macro_invocation_count": len(ast_dict.get("macro_invocations", [])),
        }
    return {
        "language": "asm",
        "kind": kind,
        "success": bool(result.success),
        "parse_errors": parse_errors,
        "findings": [],
        "metrics": metrics,
        "symbols": symbols,
    }


def _analyze_defs(text: str, kind: str) -> dict[str, Any]:
    import lucille.defs as defs

    def_kind = defs.detect_definition_kind(text)
    parsed = defs.parse_definitions(text, def_kind) if def_kind else None
    if parsed is None:
        return {
            "language": "defs",
            "kind": kind,
            "success": False,
            "parse_errors": [],
            "findings": [],
            "metrics": {"def_kind": def_kind},
            "symbols": {},
        }
    data = parsed.to_dict()
    warnings = list(data.pop("warnings", []))
    return {
        "language": "defs",
        "kind": kind,
        "success": True,
        "parse_errors": [],
        "findings": sorted(warnings, key=_canonical_key),
        "metrics": {"def_kind": def_kind},
        "symbols": data,
    }


def _analyze_source(source: Any, root: Path) -> dict[str, Any]:
    """Analyze a single discovered source file using Lucille's public API."""
    try:
        text = _read_source(source.path)
        lang = source.language
        if lang == "cobol":
            raw = _analyze_cobol(text, source.rel, source.kind)
        elif lang == "jcl":
            raw = _analyze_jcl(text, source.path, source.kind)
        elif lang == "pl1":
            raw = _analyze_pl1(text, source.rel, source.kind)
        elif lang == "asm":
            raw = _analyze_asm(text, source.rel, source.kind)
        elif lang == "defs":
            raw = _analyze_defs(text, source.kind)
        else:
            raw = {"language": lang, "kind": source.kind, "skipped": True}
    except (ImportError, SyntaxError):
        raise
    except Exception as exc:
        logger.debug("Analysis failed for %s", source.rel, exc_info=True)
        raw = {
            "language": source.language,
            "kind": source.kind,
            "success": False,
            "parse_errors": [{"type": type(exc).__name__, "message": str(exc)}],
            "findings": [],
            "metrics": {},
            "symbols": {},
        }
    return dict(normalize_value(raw, root=root))


# ---------------------------------------------------------------------------
# Scan extraction via lucille.scan.api
# ---------------------------------------------------------------------------


def _extract_scan_snapshot(corpus: Path, *, jobs: int = 1) -> dict[str, Any]:
    """Run ``lu scan`` into a temporary SQLite DB and return normalized rows."""
    import lucille.scan.api as scan_api

    with tempfile.TemporaryDirectory(prefix="lucille-diff-scan-") as tmp:
        tmp_path = Path(tmp)
        db_path = tmp_path / "scan.db"
        scan_api.scan_repository(corpus, db_path, jobs=jobs)
        con = sqlite3.connect(db_path)
        try:
            raw = _read_scan_tables(con)
        finally:
            con.close()
        return dict(normalize_value(raw, root=corpus, temp_dirs=[tmp_path]))


def _read_scan_tables(con: sqlite3.Connection) -> dict[str, Any]:
    """Read key deterministic tables from a scan SQLite DB, keying by path."""
    id_to_path: dict[int, str] = {
        int(row[0]): str(row[1]) for row in con.execute("SELECT id, path FROM files")
    }
    files = _read_scan_files(con)
    connections = _read_scan_connections(con, id_to_path)
    lint_findings = _read_scan_lint(con, id_to_path)
    entry_points = _read_scan_entry_points(con, id_to_path)
    program_metrics = _read_scan_program_metrics(con, id_to_path)
    return {
        "files": files,
        "connections": connections,
        "lint_findings": lint_findings,
        "entry_points": entry_points,
        "program_metrics": program_metrics,
    }


def _read_scan_files(con: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    rows = con.execute(
        "SELECT path, language, kind, name, parse_status, error, names_json "
        "FROM files ORDER BY path"
    ).fetchall()
    result: dict[str, dict[str, Any]] = {}
    for path, language, kind, name, status, error, names_json in rows:
        result[str(path)] = {
            "language": language,
            "kind": kind,
            "name": name,
            "parse_status": status,
            "error": error,
            "names": sorted(json.loads(names_json or "[]")),
        }
    return result


def _read_scan_connections(
    con: sqlite3.Connection, id_to_path: Mapping[int, str]
) -> list[dict[str, Any]]:
    rows = con.execute(
        "SELECT source_file_id, source_name, source_kind, type, target_name, "
        "target_kind, target_file_id, resolution, confidence, line, derived "
        "FROM connections"
    ).fetchall()
    records = [
        {
            "source_path": id_to_path.get(r[0]),
            "source_name": r[1],
            "source_kind": r[2],
            "type": r[3],
            "target_name": r[4],
            "target_kind": r[5],
            "target_path": id_to_path.get(r[6]) if r[6] is not None else None,
            "resolution": r[7],
            "confidence": r[8],
            "line": r[9],
            "derived": bool(r[10]),
        }
        for r in rows
    ]
    return sorted(records, key=_canonical_key)


def _read_scan_lint(
    con: sqlite3.Connection, id_to_path: Mapping[int, str]
) -> list[dict[str, Any]]:
    rows = con.execute(
        "SELECT file_id, language, rule, severity, path, line, col, symbol, message "
        "FROM lint_findings"
    ).fetchall()
    records = [
        {
            "file": id_to_path.get(r[0]) or r[4],
            "language": r[1],
            "rule": r[2],
            "severity": r[3],
            "line": r[5],
            "col": r[6],
            "symbol": r[7],
            "message": r[8],
        }
        for r in rows
    ]
    return sorted(records, key=_canonical_key)


def _read_scan_entry_points(
    con: sqlite3.Connection, id_to_path: Mapping[int, str]
) -> list[dict[str, Any]]:
    rows = con.execute(
        "SELECT kind, name, file_id, programs_json FROM entry_points"
    ).fetchall()
    records = [
        {
            "kind": r[0],
            "name": r[1],
            "file": id_to_path.get(r[2]) if r[2] is not None else None,
            "programs": sorted(json.loads(r[3] or "[]")),
        }
        for r in rows
    ]
    return sorted(records, key=_canonical_key)


def _read_scan_program_metrics(
    con: sqlite3.Connection, id_to_path: Mapping[int, str]
) -> dict[str, dict[str, Any]]:
    rows = con.execute(
        "SELECT file_id, validations, calculations, decisions, max_complexity, "
        "total_complexity, paragraphs, worst_paragraph FROM program_metrics"
    ).fetchall()
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        path = id_to_path.get(int(row[0]), str(row[0]))
        result[path] = {
            "validations": row[1],
            "calculations": row[2],
            "decisions": row[3],
            "max_complexity": row[4],
            "total_complexity": row[5],
            "paragraphs": row[6],
            "worst_paragraph": row[7],
        }
    return dict(sorted(result.items()))


# ---------------------------------------------------------------------------
# Snapshot generation
# ---------------------------------------------------------------------------


def build_snapshot(
    corpus: Path,
    *,
    languages: Sequence[str] | None = None,
    include_scan: bool = False,
    scan_only: bool = False,
    max_files: int | None = None,
    sniff_extensionless: bool = True,
    scan_jobs: int = 1,
) -> dict[str, Any]:
    """Run Lucille over *corpus* and return a normalized deterministic snapshot."""
    corpus_root = corpus.resolve()
    if not corpus_root.is_dir():
        raise FileNotFoundError(f"Corpus directory not found: {corpus}")

    selected = _resolve_languages(languages)
    snapshot: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "languages": list(selected),
        "files": {},
    }
    if not scan_only:
        import lucille.scan.api as scan_api

        discovered = scan_api.discover(
            corpus_root, sniff_extensionless=sniff_extensionless
        )
        filtered = sorted(
            (s for s in discovered if s.language in selected),
            key=lambda s: s.rel,
        )
        if max_files is not None:
            filtered = filtered[:max_files]
        files_out: dict[str, Any] = {}
        for source in filtered:
            rel_key = normalize_path(source.rel, root=corpus_root)
            files_out[rel_key] = _analyze_source(source, corpus_root)
        snapshot["files"] = dict(sorted(files_out.items()))

    if include_scan or scan_only:
        snapshot["scan"] = _extract_scan_snapshot(corpus_root, jobs=scan_jobs)

    return dict(normalize_value(snapshot, root=corpus_root))


def _resolve_languages(languages: Sequence[str] | None) -> tuple[str, ...]:
    if not languages:
        return SUPPORTED_LANGUAGES
    normalized = tuple(sorted({lang.strip().lower() for lang in languages if lang}))
    unknown = [lang for lang in normalized if lang not in SUPPORTED_LANGUAGES]
    if unknown:
        raise ValueError(
            f"Unsupported language(s): {', '.join(unknown)}. "
            f"Choose from: {', '.join(SUPPORTED_LANGUAGES)}"
        )
    return normalized


def save_snapshot(snapshot: Mapping[str, Any], path: Path) -> None:
    """Write *snapshot* as deterministic sorted JSON to *path*."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps_deterministic(snapshot), encoding="utf-8")


def load_snapshot(path: Path) -> dict[str, Any]:
    """Load a JSON snapshot from *path*."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Snapshot must be a JSON object: {path}")
    return data


# ---------------------------------------------------------------------------
# Structural comparison & reporting
# ---------------------------------------------------------------------------


@dataclass
class DiffReport:
    """Structured difference between two Lucille regression snapshots."""

    added_files: list[str] = field(default_factory=list)
    removed_files: list[str] = field(default_factory=list)
    changed_files: dict[str, dict[str, Any]] = field(default_factory=dict)
    scan_diff: dict[str, Any] = field(default_factory=dict)
    summary: dict[str, int] = field(default_factory=dict)

    @property
    def is_identical(self) -> bool:
        return (
            not self.added_files
            and not self.removed_files
            and not self.changed_files
            and not self.scan_diff
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "identical": self.is_identical,
            "summary": dict(self.summary),
            "added_files": list(self.added_files),
            "removed_files": list(self.removed_files),
            "changed_files": self.changed_files,
            "scan_diff": self.scan_diff,
        }

    def format_text(self) -> str:
        if self.is_identical:
            return "No differences detected (snapshots are identical)."
        lines: list[str] = ["Regression diff detected:"]
        lines.append(_format_summary_line(self.summary))
        if self.added_files:
            lines.append(f"Added files ({len(self.added_files)}):")
            lines.extend(f"  + {p}" for p in self.added_files)
        if self.removed_files:
            lines.append(f"Removed files ({len(self.removed_files)}):")
            lines.extend(f"  - {p}" for p in self.removed_files)
        for rel, file_diff in sorted(self.changed_files.items()):
            lines.append(f"Changed file: {rel}")
            lines.extend(_format_file_diff(file_diff))
        if self.scan_diff:
            lines.append("Scan differences:")
            lines.extend(_format_mapping_diff(self.scan_diff, indent="  "))
        return "\n".join(lines)


def _format_summary_line(summary: Mapping[str, int]) -> str:
    parts = [f"{k}={v}" for k, v in sorted(summary.items()) if v]
    return "Summary: " + (", ".join(parts) if parts else "differences present")


def _format_file_diff(file_diff: Mapping[str, Any]) -> list[str]:
    lines: list[str] = []
    for section, delta in sorted(file_diff.items()):
        if section in {"findings", "parse_errors"} and isinstance(delta, Mapping):
            for item in delta.get("added", []):
                lines.append(f"  + [{section}] {json.dumps(item, sort_keys=True)}")
            for item in delta.get("removed", []):
                lines.append(f"  - [{section}] {json.dumps(item, sort_keys=True)}")
        elif isinstance(delta, Mapping) and {"before", "after"} <= delta.keys():
            lines.append(f"  ~ [{section}] {delta['before']!r} -> {delta['after']!r}")
        elif isinstance(delta, Mapping):
            lines.append(f"  ~ [{section}]:")
            lines.extend(_format_mapping_diff(delta, indent="    "))
        else:
            lines.append(f"  ~ [{section}] {delta!r}")
    return lines


def _format_mapping_diff(diff: Mapping[str, Any], *, indent: str) -> list[str]:
    lines: list[str] = []
    for key, val in sorted(diff.items()):
        if isinstance(val, Mapping) and {"before", "after"} <= val.keys():
            lines.append(f"{indent}~ {key}: {val['before']!r} -> {val['after']!r}")
        elif isinstance(val, Mapping):
            lines.append(f"{indent}{key}:")
            lines.extend(_format_mapping_diff(val, indent=indent + "  "))
        elif isinstance(val, list):
            for item in val:
                lines.append(f"{indent}- {json.dumps(item, sort_keys=True)}")
        else:
            lines.append(f"{indent}{key}: {val!r}")
    return lines


def _diff_multiset(
    before: Sequence[Any], after: Sequence[Any]
) -> dict[str, list[Any]] | None:
    """Compare two lists as order-independent multisets of JSON values."""
    before_counts = Counter(_canonical_key(x) for x in before)
    after_counts = Counter(_canonical_key(x) for x in after)
    if before_counts == after_counts:
        return None
    added_keys = sorted((after_counts - before_counts).elements())
    removed_keys = sorted((before_counts - after_counts).elements())
    return {
        "added": [json.loads(k) for k in added_keys],
        "removed": [json.loads(k) for k in removed_keys],
    }


def _diff_recursive(before: Any, after: Any) -> Any:
    """Return a structured diff between *before* and *after*, or None if equal."""
    if before == after:
        return None
    if isinstance(before, Mapping) and isinstance(after, Mapping):
        out: dict[str, Any] = {}
        for key in sorted(set(before) | set(after)):
            if key not in before:
                out[key] = {"before": None, "after": after[key]}
            elif key not in after:
                out[key] = {"before": before[key], "after": None}
            else:
                sub = _diff_recursive(before[key], after[key])
                if sub is not None:
                    out[key] = sub
        return out or None
    if isinstance(before, list) and isinstance(after, list):
        return _diff_multiset(before, after)
    return {"before": before, "after": after}


def _diff_file_entry(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    diff: dict[str, Any] = {}
    for key in sorted(set(before) | set(after)):
        b_val = before.get(key)
        a_val = after.get(key)
        if b_val == a_val:
            continue
        if (
            key in {"findings", "parse_errors"}
            and isinstance(b_val, list)
            and isinstance(a_val, list)
        ):
            delta = _diff_multiset(b_val, a_val)
            if delta is not None:
                diff[key] = delta
        else:
            delta = _diff_recursive(b_val, a_val)
            if delta is not None:
                diff[key] = delta
    return diff


def _accumulate_summary(
    added_files: Sequence[str],
    removed_files: Sequence[str],
    changed_files: Mapping[str, Mapping[str, Any]],
) -> dict[str, int]:
    counts: dict[str, int] = {
        "added_files": len(added_files),
        "removed_files": len(removed_files),
        "changed_files": len(changed_files),
        "added_findings": 0,
        "removed_findings": 0,
        "added_parse_errors": 0,
        "removed_parse_errors": 0,
        "metric_changes": 0,
        "symbol_changes": 0,
    }
    for file_diff in changed_files.values():
        findings = file_diff.get("findings")
        if isinstance(findings, Mapping):
            counts["added_findings"] += len(findings.get("added", []))
            counts["removed_findings"] += len(findings.get("removed", []))
        errors = file_diff.get("parse_errors")
        if isinstance(errors, Mapping):
            counts["added_parse_errors"] += len(errors.get("added", []))
            counts["removed_parse_errors"] += len(errors.get("removed", []))
        if "metrics" in file_diff:
            counts["metric_changes"] += 1
        if "symbols" in file_diff:
            counts["symbol_changes"] += 1
    return counts


def compare_snapshots(
    baseline: Mapping[str, Any], candidate: Mapping[str, Any]
) -> DiffReport:
    """Compare two normalized snapshots and return a structured ``DiffReport``."""
    base_files = baseline.get("files", {})
    cand_files = candidate.get("files", {})
    if not isinstance(base_files, Mapping) or not isinstance(cand_files, Mapping):
        raise ValueError("Both snapshots must contain a 'files' object")

    base_keys = set(base_files)
    cand_keys = set(cand_files)
    added_files = sorted(cand_keys - base_keys)
    removed_files = sorted(base_keys - cand_keys)
    changed_files: dict[str, dict[str, Any]] = {}
    for rel in sorted(base_keys & cand_keys):
        file_diff = _diff_file_entry(base_files[rel], cand_files[rel])
        if file_diff:
            changed_files[rel] = file_diff

    scan_diff_raw = _diff_recursive(baseline.get("scan"), candidate.get("scan"))
    scan_diff = scan_diff_raw if isinstance(scan_diff_raw, dict) else {}
    summary = _accumulate_summary(added_files, removed_files, changed_files)
    return DiffReport(
        added_files=added_files,
        removed_files=removed_files,
        changed_files=changed_files,
        scan_diff=scan_diff,
        summary=summary,
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_languages_arg(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    return [part.strip() for part in raw.split(",") if part.strip()]


def _add_snapshot_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--languages",
        help=(
            "Comma-separated languages to analyze "
            f"(default: {','.join(SUPPORTED_LANGUAGES)})."
        ),
    )
    parser.add_argument(
        "--with-scan",
        action="store_true",
        help="Also run `lu scan` and include normalized scan tables.",
    )
    parser.add_argument(
        "--scan-only",
        action="store_true",
        help="Only run `lu scan` (skip direct per-file parser/analyzer pass).",
    )
    parser.add_argument(
        "--max-files",
        type=int,
        default=None,
        help="Limit per-file analysis to the first N sorted files.",
    )
    parser.add_argument(
        "--no-sniff",
        action="store_true",
        help="Disable extensionless file content sniffing during discovery.",
    )
    parser.add_argument(
        "--scan-jobs",
        type=int,
        default=1,
        help="Worker count for `lu scan` when enabled (default: 1).",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="diff_regression",
        description="Differential & regression testing snapshots for Lucille.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    snap = sub.add_parser(
        "snapshot",
        help="Capture a normalized deterministic baseline snapshot of a corpus.",
    )
    snap.add_argument("corpus", type=Path, help="Target corpus directory.")
    snap.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Write snapshot JSON to this file (default: stdout).",
    )
    _add_snapshot_options(snap)

    comp = sub.add_parser(
        "compare",
        help="Compare a baseline snapshot against another snapshot or a live corpus.",
    )
    comp.add_argument("baseline", type=Path, help="Baseline snapshot JSON file.")
    target = comp.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "--candidate",
        type=Path,
        help="Second snapshot JSON file to compare against baseline.",
    )
    target.add_argument(
        "--corpus",
        type=Path,
        help="Corpus directory to run live and compare against baseline.",
    )
    comp.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit the structural diff as JSON.",
    )
    _add_snapshot_options(comp)

    bisect = sub.add_parser(
        "bisect-check",
        help=(
            "Compare a live corpus run against a baseline with `git bisect run` "
            "exit codes (0 good, 1 bad, 125 untestable/skip)."
        ),
    )
    bisect.add_argument("baseline", type=Path, help="Baseline snapshot JSON file.")
    bisect.add_argument("corpus", type=Path, help="Target corpus directory.")
    bisect.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit the structural diff as JSON.",
    )
    _add_snapshot_options(bisect)
    return parser


def _snapshot_kwargs_from_args(
    args: argparse.Namespace, baseline: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    languages = _parse_languages_arg(args.languages)
    if languages is None and baseline is not None:
        base_langs = baseline.get("languages")
        if isinstance(base_langs, list) and all(isinstance(x, str) for x in base_langs):
            languages = base_langs
    include_scan = bool(args.with_scan)
    if not include_scan and not args.scan_only and baseline is not None:
        include_scan = "scan" in baseline
    return {
        "languages": languages,
        "include_scan": include_scan,
        "scan_only": bool(args.scan_only),
        "max_files": args.max_files,
        "sniff_extensionless": not bool(args.no_sniff),
        "scan_jobs": max(1, int(args.scan_jobs)),
    }


def _cmd_snapshot(args: argparse.Namespace) -> int:
    snapshot = build_snapshot(args.corpus, **_snapshot_kwargs_from_args(args))
    if args.output is not None:
        save_snapshot(snapshot, args.output)
        print(
            f"Wrote snapshot ({len(snapshot['files'])} files) to {args.output}",
            file=sys.stderr,
        )
    else:
        sys.stdout.write(dumps_deterministic(snapshot))
    return EXIT_OK


def _emit_report(report: DiffReport, *, as_json: bool) -> None:
    if as_json:
        sys.stdout.write(dumps_deterministic(report.to_dict()))
    else:
        print(report.format_text())


def _cmd_compare(args: argparse.Namespace) -> int:
    baseline = load_snapshot(args.baseline)
    if args.candidate is not None:
        candidate = load_snapshot(args.candidate)
    else:
        candidate = build_snapshot(
            args.corpus, **_snapshot_kwargs_from_args(args, baseline=baseline)
        )
    report = compare_snapshots(baseline, candidate)
    _emit_report(report, as_json=bool(args.as_json))
    return EXIT_OK if report.is_identical else EXIT_DIFF


def _cmd_bisect_check(args: argparse.Namespace) -> int:
    try:
        baseline = load_snapshot(args.baseline)
        candidate = build_snapshot(
            args.corpus, **_snapshot_kwargs_from_args(args, baseline=baseline)
        )
        report = compare_snapshots(baseline, candidate)
    except (
        FileNotFoundError,
        ImportError,
        SyntaxError,
        OSError,
        ValueError,
        json.JSONDecodeError,
    ) as exc:
        print(
            f"bisect-check: untestable commit ({type(exc).__name__}: {exc})",
            file=sys.stderr,
        )
        return EXIT_BISECT_SKIP
    _emit_report(report, as_json=bool(args.as_json))
    return EXIT_OK if report.is_identical else EXIT_DIFF


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        if args.command == "snapshot":
            return _cmd_snapshot(args)
        if args.command == "compare":
            return _cmd_compare(args)
        if args.command == "bisect-check":
            return _cmd_bisect_check(args)
    except (FileNotFoundError, ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
