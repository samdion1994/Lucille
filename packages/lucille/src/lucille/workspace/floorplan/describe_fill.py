"""AI-assisted filling of floorplan worksheets (``lu floorplan describe --fill``).

Reads the worksheets written by :func:`.describe.write_worksheets`, asks the
configured local AI CLI (Claude Code or GitHub Copilot via
:mod:`lucille.core.ai`) for plain-language names and one-sentence descriptions
in bounded batches, validates every returned key against the batch's expected
members and routes (rejecting hallucinated keys), checks any reported facts
against the scan database (:func:`.answers.check_facts`), and merges the
validated entries atomically into ``<out>/descriptions/<part>.json``.

Optionally, ``--architecture`` proposes ``<out>/architecture.json`` when none
exists yet, writing it only if :func:`.architecture.parse_architecture` accepts
it without errors.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.core import atomic_write
from lucille.core.ai import (
    AIConfig,
    StructuredRequest,
    prompt_budget,
    resolve_cli,
    run_structured,
)
from lucille.core.lines import split_source_lines
from lucille.workspace.floorplan import saved
from lucille.workspace.floorplan.answers import IdFixer, check_facts
from lucille.workspace.floorplan.architecture import (
    AUDIENCES,
    KINDS,
    ArchitectureError,
    assign_files,
    load_descriptions,
    parse_architecture,
)
from lucille.workspace.floorplan.describe import Worksheet, check_safe_path
from lucille.workspace.floorplan.query import GraphQuery
from lucille.workspace.floorplan.scan_facts import ScanError, ScanFacts

logger = logging.getLogger(__name__)

#: Default items per AI CLI call.
DEFAULT_BATCH_SIZE = 20
#: Maximum characters kept for a generated name or description.
MAX_NAME_CHARS = 80
MAX_DESC_CHARS = 240
#: Maximum sample file paths per directory sent when proposing architecture.json.
_ARCH_SAMPLES_PER_DIR = 8

DESCRIBE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "files": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "name": {"type": "string"},
                    "d": {"type": "string"},
                    "facts": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "subject": {"type": "string"},
                                "relation": {"type": "string"},
                                "object": {"type": "string"},
                            },
                            "required": ["subject", "relation", "object"],
                        },
                    },
                },
                "required": ["path", "name", "d"],
            },
        },
        "routes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "key": {"type": "string"},
                    "name": {"type": "string"},
                    "d": {"type": "string"},
                },
                "required": ["key", "name", "d"],
            },
        },
    },
    "required": ["files", "routes"],
}

ARCHITECTURE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "project": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "summary": {"type": "string"},
            },
            "required": ["name", "summary"],
        },
        "audience": {"type": "string", "enum": list(AUDIENCES)},
        "nodes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "label": {"type": "string"},
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "parent": {"type": ["string", "null"]},
                    "summary": {"type": "string"},
                    "paths": {"type": "array", "items": {"type": "string"}},
                    "exclude": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["id", "label", "kind", "summary", "paths"],
            },
        },
        "flows": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "steps": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "node": {"type": "string"},
                                "note": {"type": "string"},
                            },
                            "required": ["node", "note"],
                        },
                    },
                },
                "required": ["id", "title", "steps"],
            },
        },
        "tour": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "node": {"type": "string"},
                    "title": {"type": "string"},
                    "note": {"type": "string"},
                },
                "required": ["node", "title", "note"],
            },
        },
    },
    "required": ["project", "audience", "nodes"],
}

_DESCRIBE_INSTRUCTIONS = (
    "You name mainframe programs, copybooks, jobs, definitions, and CICS "
    "transactions for an interactive architecture map. Work strictly from the "
    "scanned facts and header comments in the worksheet below: never invent "
    "programs, files, tables, or datasets that are not listed. For each item, "
    "return a short plain-language 'name' (2 to 6 words) and a concise "
    "one-sentence 'd' (under 160 characters) saying what it does today. Copy "
    "each item's exact 'path' or route 'key' verbatim. Optionally include "
    "verifiable 'facts' ({subject, relation, object}) only for relationships "
    "explicitly stated in the worksheet."
)

_ARCH_INSTRUCTIONS = (
    "You organize a mainframe checkout into 3 to 9 clear business areas for "
    "Lucille's floorplan architecture.json. Every node id must use only "
    "letters, digits, '.', '_' or '-' (never 'unassigned' or 'ext.*'). Every "
    "node's 'paths' must be glob patterns relative to the repository root "
    "covering the listed files. Use audience 'everyone' and plain business "
    "language. Only reference node ids or exact file paths from the summary."
)

_HEADING_RE = re.compile(r"^###\s+(.+?)\s*$")


@dataclass
class FillReport:
    """Summary of one ``lu floorplan describe --fill`` run."""

    engine: str
    model: str | None = None
    files_filled: int = 0
    routes_filled: int = 0
    reviewed_updated: int = 0
    filled_paths: list[str] = field(default_factory=list)
    rejected_keys: list[str] = field(default_factory=list)
    facts_verified: int = 0
    facts_unverified: int = 0
    architecture_written: bool = False
    architecture_warnings: list[str] = field(default_factory=list)
    batches: int = 0
    warnings: list[str] = field(default_factory=list)


def _clean_line(text: Any, limit: int) -> str:
    if not isinstance(text, str):
        return ""
    compact = " ".join(text.split())
    return compact[:limit].rstrip()


def _parse_worksheet_sections(text: str) -> dict[str, str]:
    """Split a worksheet Markdown file into ``{item_key: block_text}``."""
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in split_source_lines(text):
        match = _HEADING_RE.match(line)
        if match:
            current = match.group(1)
            sections[current] = [line]
        elif current is not None:
            sections[current].append(line)
    return {key: "\n".join(lines).strip() for key, lines in sections.items()}


_check_safe_path = check_safe_path


def _truncate_block(text: str, budget: int) -> str:
    if len(text) <= budget:
        return text
    cutoff = max(0, budget - 20)
    return text[:cutoff].rstrip() + "\n... (truncated)"


def _chunk_by_budget(
    items: list[tuple[str, str]],
    sections: dict[str, str],
    size: int,
    budget: int,
) -> list[list[tuple[str, str]]]:
    step = max(1, size)
    batches: list[list[tuple[str, str]]] = []
    cur: list[tuple[str, str]] = []
    cur_chars = 0
    for item in items:
        _, key = item
        block_len = min(len(sections.get(key, f"### {key}")), budget) + 2
        if cur and (len(cur) >= step or cur_chars + block_len > budget):
            batches.append(cur)
            cur = []
            cur_chars = 0
        cur.append(item)
        cur_chars += block_len
    if cur:
        batches.append(cur)
    return batches


def _match_file_key(raw: Any, expected: set[str], fixer: IdFixer) -> str | None:
    if not isinstance(raw, str):
        return None
    key = raw.strip()
    if key in expected:
        return key
    fixed = fixer.fix(key)
    if fixed and fixed.startswith("f:"):
        candidate = fixed[2:]
        if candidate in expected:
            return candidate
    bare = key.removeprefix("f:")
    if bare in expected:
        return bare
    return None


def _match_route_key(raw: Any, expected: set[str]) -> str | None:
    if not isinstance(raw, str):
        return None
    key = raw.strip()
    if key in expected:
        return key
    cleaned = re.sub(r"^route:\s*", "", key, flags=re.IGNORECASE).strip()
    if cleaned in expected:
        return cleaned
    upper = cleaned.upper()
    if upper in expected:
        return upper
    body = re.sub(r"^TRAN\s+", "", upper)
    prefixed = f"TRAN {body}"
    return prefixed if prefixed in expected else None


def _verify_entry_facts(
    entry: dict[str, Any], scan_facts: ScanFacts | None, report: FillReport
) -> None:
    if scan_facts is None or not isinstance(entry.get("facts"), list):
        return
    for check in check_facts({"facts": entry["facts"]}, scan_facts):
        if check.get("verdict") == "found":
            report.facts_verified += 1
        else:
            report.facts_unverified += 1


def _collect_batch_entries(
    data: dict[str, Any],
    expected_files: set[str],
    expected_routes: set[str],
    fixer: IdFixer,
    scan_facts: ScanFacts | None,
    report: FillReport,
) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
    files_out: dict[str, dict[str, str]] = {}
    routes_out: dict[str, dict[str, str]] = {}
    raw_files = data.get("files")
    for row in raw_files if isinstance(raw_files, list) else []:
        if not isinstance(row, dict):
            continue
        matched = _match_file_key(row.get("path"), expected_files, fixer)
        if matched is None:
            report.rejected_keys.append(str(row.get("path") or ""))
            continue
        desc = _clean_line(row.get("d"), MAX_DESC_CHARS)
        if not desc:
            continue
        name = _clean_line(row.get("name"), MAX_NAME_CHARS)
        files_out[matched] = {"name": name, "d": desc}
        _verify_entry_facts(row, scan_facts, report)
    raw_routes = data.get("routes")
    for row in raw_routes if isinstance(raw_routes, list) else []:
        if not isinstance(row, dict):
            continue
        matched = _match_route_key(row.get("key"), expected_routes)
        if matched is None:
            report.rejected_keys.append(str(row.get("key") or ""))
            continue
        desc = _clean_line(row.get("d"), MAX_DESC_CHARS)
        if not desc:
            continue
        name = _clean_line(row.get("name"), MAX_NAME_CHARS)
        routes_out[matched] = {"name": name, "d": desc}
    return files_out, routes_out


def _description_owners(out: Path) -> dict[str, Path]:
    """Map each described file key to the winning ``descriptions/*.json`` file."""
    folder = out / "descriptions"
    if folder.is_symlink():
        _check_safe_path(folder, out)
    if not folder.is_dir():
        return {}
    owners: dict[str, Path] = {}
    for path in sorted(folder.glob("*.json")):
        _check_safe_path(path, out)
        try:
            raw = json.loads(path.read_text("utf-8-sig"))
        except (OSError, ValueError):
            continue
        files_map = raw.get("files") if isinstance(raw, dict) else None
        if not isinstance(files_map, dict):
            continue
        for key, entry in files_map.items():
            if isinstance(entry, dict) and entry.get("d"):
                owners[key] = path
    return owners


def _load_json_dict(path: Path) -> dict[str, Any]:
    try:
        current = json.loads(path.read_text("utf-8-sig")) if path.is_file() else {}
    except ValueError:
        return {}
    return current if isinstance(current, dict) else {}


def _merge_description_file(
    path: Path,
    new_files: dict[str, dict[str, str]],
    new_routes: dict[str, dict[str, str]],
    review_set: set[str],
    *,
    out: Path | None = None,
) -> tuple[int, int, int, list[str]]:
    """Merge validated AI descriptions into *path*, preserving existing text."""
    if out is not None:
        _check_safe_path(path, out)
    current = _load_json_dict(path)
    files_map = current.get("files")
    if not isinstance(files_map, dict):
        files_map = current["files"] = {}
    routes_map = current.get("routes")
    if not isinstance(routes_map, dict):
        routes_map = current["routes"] = {}
    added_files = 0
    updated_review = 0
    filled_paths: list[str] = []
    for key, entry in new_files.items():
        existing = files_map.get(key)
        if isinstance(existing, dict) and existing.get("d") and key not in review_set:
            continue
        files_map[key] = entry
        filled_paths.append(key)
        if key in review_set:
            updated_review += 1
        else:
            added_files += 1
    added_routes = 0
    for key, entry in new_routes.items():
        existing = routes_map.get(key)
        if isinstance(existing, dict) and existing.get("d"):
            continue
        routes_map[key] = entry
        added_routes += 1
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write.write_text(
        path, json.dumps(current, indent=2, ensure_ascii=False) + "\n"
    )
    return added_files, added_routes, updated_review, filled_paths


def _persist_batch_entries(
    default_path: Path,
    f_out: dict[str, dict[str, str]],
    r_out: dict[str, dict[str, str]],
    review_set: set[str],
    owners: dict[str, Path],
    out: Path,
    report: FillReport,
) -> None:
    if not f_out and not r_out:
        return
    by_target: dict[Path, dict[str, dict[str, str]]] = {}
    for key, entry in f_out.items():
        target = owners[key] if key in review_set and key in owners else default_path
        by_target.setdefault(target, {})[key] = entry
    if r_out:
        by_target.setdefault(default_path, {})
    for target, files_for_target in by_target.items():
        routes_for_target = r_out if target == default_path else {}
        added_f, added_r, updated_rev, paths = _merge_description_file(
            target, files_for_target, routes_for_target, review_set, out=out
        )
        for p in paths:
            owners[p] = target
        report.files_filled += added_f
        report.routes_filled += added_r
        report.reviewed_updated += updated_rev
        report.filled_paths.extend(paths)


def _batch_prompt(
    sheet: Worksheet,
    batch: list[tuple[str, str]],
    sections: dict[str, str],
    budget: int,
) -> str:
    header = (
        f"Part: {sheet.node} (descriptions/{sheet.key}.json)\n\n"
        "Describe each member and transaction below:\n\n"
    )
    per_item_cap = max(200, budget - len(header))
    blocks = [
        _truncate_block(sections.get(key, f"### {key}"), per_item_cap)
        for _, key in batch
    ]
    return header + "\n\n".join(blocks)


def _fill_sheet(
    sheet: Worksheet,
    *,
    out: Path,
    repo: Path,
    engine: str,
    command: list[str],
    config: AIConfig,
    batch_size: int,
    fixer: IdFixer,
    scan_facts: ScanFacts | None,
    owners: dict[str, Path],
    report: FillReport,
) -> None:
    ws_path = out / ".cache" / "worksheets" / f"{sheet.key}.md"
    _check_safe_path(ws_path, out)
    sections = (
        _parse_worksheet_sections(ws_path.read_text("utf-8"))
        if ws_path.is_file()
        else {}
    )
    pending: list[tuple[str, str]] = [
        *[("file", p) for p in sheet.files],
        *[("file", p) for p in sheet.review],
        *[("route", r) for r in sheet.routes],
    ]
    if not pending:
        return
    budget = prompt_budget(engine)
    desc_path = out / "descriptions" / f"{sheet.key}.json"
    _check_safe_path(desc_path, out)
    review_set = set(sheet.review)
    for batch in _chunk_by_budget(pending, sections, batch_size, budget):
        exp_files = {key for kind, key in batch if kind == "file"}
        exp_routes = {key for kind, key in batch if kind == "route"}
        result = run_structured(
            StructuredRequest(
                prompt=_batch_prompt(sheet, batch, sections, budget),
                instructions=_DESCRIBE_INSTRUCTIONS,
                schema=DESCRIBE_SCHEMA,
                allow_read=False,
            ),
            engine=engine,
            command=command,
            cwd=repo,
            model=config.model,
            timeout=config.timeout,
            max_turns=config.max_turns,
        )
        report.batches += 1
        f_out, r_out = _collect_batch_entries(
            result.data, exp_files, exp_routes, fixer, scan_facts, report
        )
        _persist_batch_entries(desc_path, f_out, r_out, review_set, owners, out, report)


def _architecture_prompt(graph: dict[str, Any], repo: Path, budget: int) -> str:
    by_dir: dict[str, list[str]] = {}
    prefixes: Counter[str] = Counter()
    for entry in graph.get("files", []):
        path = str(entry.get("p") or "")
        if not path:
            continue
        folder = path.rpartition("/")[0] or "."
        by_dir.setdefault(folder, []).append(path)
        stem = Path(path).stem.upper()
        if len(stem) >= 2:
            prefixes[stem[:2]] += 1
    lines = [
        f"Repository: {repo.name}",
        f"Total files: {len(graph.get('files', []))}",
        f"Transactions: {len(graph.get('routes', []))}",
        "",
        "Directories and sample files:",
    ]
    for folder in sorted(by_dir):
        paths = sorted(by_dir[folder])
        sample = ", ".join(paths[:_ARCH_SAMPLES_PER_DIR])
        extra = (
            f" (+{len(paths) - _ARCH_SAMPLES_PER_DIR} more)"
            if len(paths) > _ARCH_SAMPLES_PER_DIR
            else ""
        )
        lines.append(f"- {folder} ({len(paths)} files): {sample}{extra}")
    if prefixes:
        top = ", ".join(f"{p}* ({n})" for p, n in prefixes.most_common(12))
        lines += ["", f"Common 2-letter prefixes: {top}"]
    routes = [str(r.get("p") or "") for r in graph.get("routes", [])[:20]]
    if routes:
        lines += ["", "CICS transactions: " + ", ".join(routes)]
    return _truncate_block("\n".join(lines), budget)


def _fill_architecture(
    graph: dict[str, Any],
    repo: Path,
    out: Path,
    engine: str,
    command: list[str],
    config: AIConfig,
    report: FillReport,
) -> None:
    arch_path = out / "architecture.json"
    _check_safe_path(arch_path, out)
    if arch_path.is_file() or not graph.get("files"):
        return
    result = run_structured(
        StructuredRequest(
            prompt=_architecture_prompt(graph, repo, prompt_budget(engine)),
            instructions=_ARCH_INSTRUCTIONS,
            schema=ARCHITECTURE_SCHEMA,
            allow_read=False,
        ),
        engine=engine,
        command=command,
        cwd=repo,
        model=config.model,
        timeout=config.timeout,
        max_turns=config.max_turns,
    )
    report.batches += 1
    raw = result.data
    try:
        arch = parse_architecture(raw)
    except ArchitectureError as exc:
        report.warnings.append(
            f"proposed architecture.json failed validation and was not written: {exc}"
        )
        return
    file_paths = [str(f["p"]) for f in graph.get("files", []) if f.get("p")]
    _, warnings = assign_files(arch, file_paths)
    atomic_write.write_text(
        arch_path, json.dumps(raw, indent=2, ensure_ascii=False) + "\n"
    )
    report.architecture_written = True
    report.architecture_warnings = warnings


def _open_scan_facts(db: Path | str | None) -> ScanFacts | None:
    if db is None:
        return None
    try:
        return ScanFacts(db)
    except ScanError as exc:
        logger.debug("could not open scan DB for fact checking: %s", exc, exc_info=True)
        return None


def _record_persisted(out: Path, report: FillReport, now: dict[str, str]) -> None:
    updated = load_descriptions(out)
    saved.stale_descriptions(out, updated.files, now)
    saved.mark_reviewed(out, report.filled_paths, now)


def fill_descriptions(
    sheets: list[Worksheet],
    graph: dict[str, Any],
    out: Path,
    repo: Path,
    config: AIConfig,
    *,
    db: Path | str | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    generate_architecture: bool = False,
    now: dict[str, str] | None = None,
) -> FillReport:
    """Fill worksheet descriptions (and optionally ``architecture.json``) via AI CLI."""
    engine, command = resolve_cli(config, repo=repo)
    report = FillReport(engine=engine, model=config.model)
    fixer = IdFixer(GraphQuery(graph))
    owners = _description_owners(out)
    scan_facts = _open_scan_facts(db)
    try:
        if generate_architecture:
            _fill_architecture(graph, repo, out, engine, command, config, report)
        for sheet in sheets:
            _fill_sheet(
                sheet,
                out=out,
                repo=repo,
                engine=engine,
                command=command,
                config=config,
                batch_size=batch_size,
                fixer=fixer,
                scan_facts=scan_facts,
                owners=owners,
                report=report,
            )
    finally:
        if scan_facts is not None:
            scan_facts.close()
        if now is not None and report.filled_paths:
            _record_persisted(out, report, now)
    if report.files_filled or report.routes_filled or report.reviewed_updated:
        load_descriptions(out)
    return report
