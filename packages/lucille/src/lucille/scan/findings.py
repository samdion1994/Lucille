"""Lint findings and unused code, kept in the scan database (schema 10).

A scan already reads every program; these two tables keep what reading it
found wrong or unused, every row, so the map, ``lu metrics`` and an agent
read rows instead of linting a checkout or walking its graph again:

``lint_findings``
    Every finding of ``lu cobol lint`` (every rule, default severities, the
    program read with its copybooks; an inline ``cobol-lint:`` comment
    silences one as it does for the command) and of ``lu jcl lint`` (every
    rule of a job or PROC file, default ``[jcl.lint]`` config; ``jcl-lint:
    disable`` comments apply). ``path`` is the file the finding is in (a
    copybook's, when the program brought it in), ``line`` and ``col`` the
    place in that file. A project's own lint settings (``lucille.toml``'s
    ``lint`` severities, ``[jcl.lint]``) are not applied: the rows are the
    defaults, so two checkouts compare.
``unused_code``
    What nothing uses, one row each, by ``kind``:

    - ``program``: a COBOL, PL/I or assembler program the tree of no batch
      job, CSD transaction, CICS, IMS or MQ entry point reaches (an ENTRY
      statement alone does not count). As for ``lu cobol analyze unused``,
      "no known caller" is not proof: a scheduler or another system can
      start a program these files never mention.
    - ``copybook``: a COBOL copybook no program or copybook COPYs (or
      ``EXEC SQL INCLUDE``\\ s).
    - ``paragraph``: a paragraph or section of a program that no path
      reaches (``DeadCodeAnalyzer``).
    - ``field``: a data item a program declares itself and never names (one
      used through its group is not listed).
    - ``copybook_field``: a field a copybook declares that no scanned program
      names or reaches through a group (``field_metrics``), in a copybook
      some program COPYs (an unused copybook's own row covers its fields).

The per-file rows (lint, paragraphs, fields) are worked out as each file is
read and kept in its extraction (``ScannedFile.measures``: ``lint``,
``dead``, ``unused``), so an incremental scan reuses them for an unchanged
file. The rest are read off the stored connections and flows.
"""

from __future__ import annotations

import fnmatch
import functools
import logging
import os
import sqlite3
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from lucille.cobol import api as cobol_api
from lucille.jcl import api as jcl_api
from lucille.scan.model import CALLS, EXECUTES, INCLUDES

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE lint_findings (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES files(id),
    language TEXT NOT NULL,
    rule TEXT NOT NULL,
    severity TEXT NOT NULL,
    path TEXT NOT NULL,
    line INTEGER,
    col INTEGER,
    symbol TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL
);
CREATE TABLE unused_code (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES files(id),
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    line INTEGER,
    reason TEXT NOT NULL
);
CREATE INDEX ix_lint_findings_file ON lint_findings(file_id);
CREATE INDEX ix_lint_findings_rule ON lint_findings(rule);
CREATE INDEX ix_unused_code_file ON unused_code(file_id);
CREATE INDEX ix_unused_code_kind ON unused_code(kind);
"""

#: The tables above.
TABLES = ("lint_findings", "unused_code")

#: ``unused_code.kind`` values, in report order.
UNUSED_KINDS = ("program", "copybook", "paragraph", "field", "copybook_field")

_REASONS = {
    "program": "no job, transaction or entry point reaches it",
    "copybook": "no program or copybook COPYs it",
    "paragraph": "no path through the program reaches it",
    "field": "the program declares it and never names it",
    "copybook_field": "no scanned program names it or reaches it through a group",
}

_PROGRAM_LANGUAGES = ("cobol", "pl1", "asm")

#: A stored lint row: [rule, severity, path, line, col, symbol, message].
LintRow = list[Any]


# -- lint, per file ---------------------------------------------------------


def _relative(path: str, rel: str, abs_path: str) -> str:
    """*path* (a file a finding is in) as the scan names files: relative to
    the checkout when it is under it, else as given (with ``/``)."""
    if path in (rel, abs_path):
        return rel
    # Windows paths name folders with "\\": compare and cut with "/".
    path, rel, abs_path = (p.replace("\\", "/") for p in (path, rel, abs_path))
    if path in (rel, abs_path):
        return rel
    root = abs_path[: len(abs_path) - len(rel)] if abs_path.endswith(rel) else ""
    try:
        if root and os.path.isabs(path):
            inside = os.path.relpath(path, root).replace("\\", "/")
            if not inside.startswith("../"):
                return inside
    except ValueError:  # another drive (Windows)
        pass
    return path


def _on_disk(result: Any, rel: str, abs_path: str) -> dict[int, tuple[str, int]]:
    """The parse's line map with the program itself named by *abs_path*,
    so the lint helpers that read files read the right one."""
    found = getattr(result, "expansion_source_map", None) or {}
    if not found:
        return {}
    return {
        line: (abs_path if file == rel else file, number)
        for line, (file, number) in found.items()
    }


def _lint_policy(folder: str) -> Any:
    """The ``[cobol.lint]`` settings of the config at or above *folder*
    (``None`` when there is none or it cannot be read); cached until a
    ``lucille.toml`` at or above it changes (one process may scan again
    after an edit)."""
    return _lint_policy_at(folder, _config_stamp(folder))


def _config_stamp(folder: str) -> tuple[tuple[str, int, int], ...]:
    """``(path, mtime_ns, size)`` of each ``lucille.toml`` and
    ``pyproject.toml`` (``[tool.lucille]``) at or above *folder*: what the
    cached policy depends on."""
    found: list[tuple[str, int, int]] = []
    here = Path(folder).resolve()
    for place in (here, *here.parents):
        for candidate in (place / "lucille.toml", place / "pyproject.toml"):
            try:
                info = candidate.stat()
            except OSError:
                continue
            found.append((str(candidate), info.st_mtime_ns, info.st_size))
    return tuple(found)


@functools.lru_cache(maxsize=64)
def _lint_policy_at(folder: str, stamp: tuple[tuple[str, int, int], ...]) -> Any:
    del stamp  # part of the cache key only
    try:
        return cobol_api.load_project_config(Path(folder)).lint
    except Exception:  # ConfigError, an unreadable file
        logger.debug("lint settings not read for %s", folder, exc_info=True)
        return None


def _lint_excluded(abs_path: str, patterns: Sequence[str]) -> bool:
    """Whether *abs_path* matches a ``lint.exclude`` glob, as ``lu cobol
    lint`` matches it (the config's patterns are absolute)."""
    path = abs_path.replace("\\", "/")
    return any(
        fnmatch.fnmatch(candidate, pattern)
        or fnmatch.fnmatch(candidate, pattern + "/*")
        for pattern in patterns
        for candidate in (abs_path, path)
    )


def _selected_rules(policy: Any) -> list[str] | None:
    """The rules ``lu cobol lint`` runs under *policy*: ``lint.rules`` (or
    all) less ``lint.disable``; ``None`` for the default set."""
    if policy is None or not (policy.rules or policy.disable):
        return None
    disabled = set(policy.disable)
    return [r for r in (policy.rules or cobol_api.LINT_RULES) if r not in disabled]


def _cobol_report(
    result: Any, rel: str, abs_path: str, text: str, ctx: Any = None
) -> Any:
    policy = _lint_policy(os.path.dirname(abs_path))
    if policy is not None and _lint_excluded(abs_path, policy.exclude):
        return None
    selected = _selected_rules(policy)
    report = cobol_api.LintAnalyzer(selected).analyze(
        ctx if ctx is not None else result.ast,
        copybook_item_names=cobol_api.copybook_item_names(
            result.ast, getattr(result, "expansion_source_map", None), rel
        ),
    )
    cobol_api.add_parse_errors(report, list(getattr(result, "errors", None) or []))
    expanded = _on_disk(result, rel, abs_path)
    source_map = expanded or {
        f.location.line: (abs_path, f.location.line)
        for f in report.findings
        if f.location is not None
    }
    cobol_api.apply_lint_source_map(
        report, source_map, cobol_api.source_column_offsets(abs_path)
    )
    cobol_api.add_line_length_findings(
        report,
        abs_path,
        expanded or None,
        None,
        getattr(result, "expansion_copybooks", None) or (),
    )
    if selected is not None:  # line-length is added outside the analyzer
        kept = {*selected, "parse"}
        report.findings = [f for f in report.findings if f.rule in kept]
    if policy is not None and policy.severity:
        cobol_api.apply_severity_overrides(report, dict(policy.severity))
    cobol_api.apply_suppressions(report, abs_path, _reader(abs_path, text))
    return report


def _reader(abs_path: str, text: str) -> Callable[[str], str | None]:
    def read(path: str) -> str | None:
        if path == abs_path:
            return text
        # Decoded as the scan decodes a program (a cp037 copybook too), so
        # its inline suppressions are read.
        try:
            return str(cobol_api.read_program_source(path))
        except Exception:  # EncodingError, the read failing included
            logger.debug("cannot read %s for suppressions", path, exc_info=True)
            return None

    return read


def cobol_lint(
    result: Any, rel: str, abs_path: str, text: str, ctx: Any = None
) -> list[LintRow]:
    """``lu cobol lint``'s findings for the program a parse *result* holds
    (file *rel*, on disk at *abs_path*, its text *text*), as stored rows;
    ``[]`` when it has no AST or the lint fails (logged at debug). *ctx* is
    the program's ``ProgramContext``, when the caller has one: the analyses
    lint shares with the scan's other passes then run once."""
    if getattr(result, "ast", None) is None:
        return []
    try:
        report = _cobol_report(result, rel, abs_path, text, ctx)
    except Exception:
        logger.debug("lint failed for %s", rel, exc_info=True)
        return []
    if report is None:  # lint.exclude names it
        return []
    rows: list[LintRow] = []
    for f in report.findings:
        if f.origin_file is not None and f.origin_line is not None:
            path, line, col = f.origin_file, f.origin_line, f.origin_column
        else:
            path = rel
            line = f.location.line if f.location else None
            col = None
        rows.append(
            [
                f.rule,
                f.severity,
                _relative(path, rel, abs_path),
                line,
                col,
                f.symbol or "",
                f.message,
            ]
        )
    return rows


def jcl_lint(
    job: Any,
    text: str,
    rel: str,
    skipped: Sequence[Any] = (),
    *,
    validate: bool = False,
) -> list[LintRow]:
    """``lu jcl lint``'s findings for the parsed *job* of *text* (file
    *rel*), as stored rows: one ``JCL-PARSE-000`` error per statement the
    recovering parser *skipped* that validation did not report, the
    ``JCL-VALID-000`` errors basic validation finds when *validate* (a job;
    ``lu jcl lint`` does not validate a PROC member either), then the
    rules' findings, ``jcl-lint: disable`` comments applied to all. A step
    that fails is logged at debug and leaves its rows out."""
    config = jcl_api.LintConfig()
    found: list[Any] = []
    if validate:
        try:
            found.extend(jcl_api.invalid_jcl_findings(text, config))
        except Exception:
            logger.debug("JCL validation failed for %s", rel, exc_info=True)
    try:
        found.extend(jcl_api.lint_job(job, config, source=text))
    except Exception:
        logger.debug("JCL lint failed for %s", rel, exc_info=True)
    # Validation reports a rejected statement itself: one row for it.
    validated = {
        f.line_number for f in found if f.error_code == jcl_api.INVALID_JCL_CODE
    }
    rejected = [
        jcl_api.ValidationError(
            message=f"Not parsed: {s.message}",
            error_type=jcl_api.ErrorType.SYNTAX_ERROR,
            line_number=s.line or None,
            severity=jcl_api.Severity.ERROR,
            error_code=jcl_api.PARSE_ERROR_CODE,
        )
        for s in skipped
        if s.line not in validated
    ]
    if rejected:  # a `jcl-lint: disable` comment silences these too
        rejected = jcl_api.parse_suppressions(text).filter(rejected)
    rows: list[LintRow] = []
    rows.extend(
        [
            f.error_code or "",
            (f.severity or jcl_api.Severity.ERROR).name.lower(),
            rel,
            f.line_number or None,
            None,
            "",
            f.message,
        ]
        for f in (*rejected, *found)
    )
    return rows


# -- the rows ---------------------------------------------------------------


def lint_rows(
    files: list[Any], ids: dict[str, int], languages: dict[int, str]
) -> list[tuple[Any, ...]]:
    """``lint_findings`` rows of every file whose extraction kept lint."""
    rows: list[tuple[Any, ...]] = []
    for f in files:
        file_id = ids.get(f.path)
        if file_id is None:
            continue
        for found in f.measures.get("lint") or []:
            rule, severity, path, line, col, symbol, message = found
            rows.append(
                (
                    file_id,
                    languages.get(file_id, ""),
                    rule,
                    severity,
                    path,
                    line,
                    col,
                    symbol,
                    message,
                )
            )
    return rows


def _row(file_id: int, kind: str, name: str, line: Any) -> tuple[Any, ...]:
    return (file_id, kind, name, line, _REASONS[kind])


#: The connections a call tree walks (``lucille.scan.call_tree``).
_WALKED = (CALLS, EXECUTES, INCLUDES)


def _unreached_programs(con: sqlite3.Connection) -> list[tuple[Any, ...]]:
    # The call trees stop MAX_DEPTH levels down: from what they reached,
    # the walk goes on over the stored connections to the end.
    marks = ", ".join("?" for _ in _PROGRAM_LANGUAGES)
    walked = ", ".join("?" for _ in _WALKED)
    found = con.execute(
        "WITH RECURSIVE reached(id) AS ("
        "  SELECT n.file_id FROM flow_nodes n"
        "  JOIN entry_points e ON e.id = n.entry_point_id"
        "  WHERE n.file_id IS NOT NULL AND e.kind != 'program_entry'"
        "  UNION SELECT file_id FROM entry_points"
        "  WHERE kind != 'program_entry' AND file_id IS NOT NULL"
        "  UNION SELECT c.target_file_id FROM connections c"
        "  JOIN reached r ON c.source_file_id = r.id"
        f"  WHERE c.type IN ({walked}) AND c.target_file_id IS NOT NULL"
        ") SELECT f.id, f.name FROM files f"
        f" WHERE f.kind = 'program' AND f.language IN ({marks})"
        " AND f.id NOT IN (SELECT id FROM reached) ORDER BY f.path",
        (*_WALKED, *_PROGRAM_LANGUAGES),
    )
    return [_row(file_id, "program", name, None) for file_id, name in found]


def _uncopied_copybooks(con: sqlite3.Connection) -> list[tuple[Any, ...]]:
    found = con.execute(
        "SELECT f.id, f.name FROM files f"
        " WHERE f.kind = 'copybook' AND f.language = 'cobol'"
        " AND f.id NOT IN (SELECT target_file_id FROM connections"
        "  WHERE type = ? AND target_file_id IS NOT NULL"
        "  AND target_file_id != source_file_id)"
        " ORDER BY f.path",
        (INCLUDES,),
    )
    return [_row(file_id, "copybook", name, None) for file_id, name in found]


def _unused_copybook_fields(con: sqlite3.Connection) -> list[tuple[Any, ...]]:
    # The fields of a copybook nothing COPYs are left out: its own row
    # says so for all of them.
    found = con.execute(
        "SELECT file_id, field, line FROM field_metrics"
        " WHERE programs = 0 AND via_group = 0 AND file_id IN ("
        "  SELECT target_file_id FROM connections WHERE type = ?"
        "  AND target_file_id IS NOT NULL AND target_file_id != source_file_id)"
        " ORDER BY file_id, line, field",
        (INCLUDES,),
    )
    return [
        _row(file_id, "copybook_field", name, line) for file_id, name, line in found
    ]


def unused_rows(
    con: sqlite3.Connection, measures: dict[int, dict[str, Any]], reached: bool
) -> list[tuple[Any, ...]]:
    """``unused_code`` rows: the programs and copybooks nothing uses (read
    off *con*: programs only when *reached*, the flows having been stored),
    each program's dead paragraphs and unused fields (*measures*, by file
    id) and the copybook fields no program uses (``field_metrics``)."""
    rows = _unreached_programs(con) if reached else []
    rows += _uncopied_copybooks(con)
    for file_id, m in sorted(measures.items()):
        rows += [_row(file_id, "paragraph", n, ln) for n, ln in m.get("dead") or []]
        rows += [_row(file_id, "field", n, ln) for n, ln in m.get("unused") or []]
    rows += _unused_copybook_fields(con)
    return rows
