"""AI-assisted plain-language enrichment for ``lu docs --enrich``.

Translates scanned program/job metadata and deterministic business rules into
plain-language overviews and analyst-friendly rule descriptions via the
configured local AI CLI (Claude Code or GitHub Copilot, through
:mod:`lucille.core.ai`).

Enrichments are cached per member in ``<out>/.cache/enrich.json`` keyed by the
member's scanned content hash, a digest of its extracted business rules, the AI
engine/model, and :data:`ENRICH_VERSION`, so unchanged members cost zero AI
calls on subsequent runs. Every rendered section keeps clear provenance
separating AI prose from Lucille's deterministic scan facts.
"""

from __future__ import annotations

import hashlib
import json
import logging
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
from lucille.core.paths import is_within_directory
from lucille.workspace.docs.book import Book, Member
from lucille.workspace.docs.markdown import data_use
from lucille.workspace.floorplan.purpose import purpose

logger = logging.getLogger(__name__)

#: Bumped whenever the prompt or cache entry shape changes.
ENRICH_VERSION = 1
#: Default members per AI CLI batch.
DEFAULT_BATCH_SIZE = 10
#: Cache file stored under the docs output folder.
CACHE_FILE = Path(".cache") / "enrich.json"
#: Maximum rules per member sent to the AI CLI.
MAX_RULES_PER_MEMBER = 60
#: Maximum lengths kept for generated text.
MAX_SUMMARY_CHARS = 600
MAX_RULE_CHARS = 240

ENRICH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "members": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "summary": {"type": "string"},
                    "rules": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "index": {"type": "integer"},
                                "plain": {"type": "string"},
                            },
                            "required": ["index", "plain"],
                        },
                    },
                },
                "required": ["path", "summary", "rules"],
            },
        }
    },
    "required": ["members"],
}

_ENRICH_INSTRUCTIONS = (
    "You write clear, plain-English documentation for mainframe programs and "
    "batch jobs strictly from Lucille's deterministic scan facts. Never invent "
    "programs, tables, files, datasets, or behavior that are not present in the "
    "facts provided. For each member:\n"
    "1. Copy its exact 'path' verbatim.\n"
    "2. Write a 1 to 3 sentence plain-language 'summary' explaining what it "
    "does for a developer or business analyst.\n"
    "3. For each numbered business rule [i] listed under that member, return "
    "{index: i, plain: ...} rewriting the rule in plain English (e.g. 'When "
    "customer ID is zero, record a missing-ID error message') without losing "
    "the actual condition or effect. If a member lists no rules, return an "
    "empty 'rules' array."
)


@dataclass(frozen=True)
class MemberEnrichment:
    """AI-generated plain-language text for one scanned member."""

    summary: str
    rules: dict[int, str]
    engine: str
    model: str | None = None


@dataclass
class EnrichReport:
    """Summary of one ``lu docs --enrich`` run."""

    engine: str
    model: str | None = None
    enriched: int = 0
    cached: int = 0
    batches: int = 0
    rejected_paths: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine": self.engine,
            "model": self.model,
            "enriched": self.enriched,
            "cached": self.cached,
            "batches": self.batches,
            "rejected_paths": list(self.rejected_paths),
            "warnings": list(self.warnings),
        }


def _rules_digest(rules: list[dict[str, Any]]) -> str:
    payload = [
        (
            r.get("kind", ""),
            r.get("text", ""),
            r.get("line", 0),
            r.get("paragraph", ""),
            r.get("copybook", ""),
        )
        for r in rules[:MAX_RULES_PER_MEMBER]
    ]
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _cache_key(
    member: Member,
    digest: str,
    rules: list[dict[str, Any]],
    engine: str,
    model: str | None,
) -> str:
    digest_hash = hashlib.sha256(digest.encode("utf-8")).hexdigest()[:16]
    blob = json.dumps(
        {
            "v": ENRICH_VERSION,
            "sha": member.sha,
            "digest": digest_hash,
            "rules": _rules_digest(rules),
            "engine": engine,
            "model": model or "",
        },
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _check_safe_cache_path(path: Path, out: Path) -> None:
    """Refuse symlinks or escapes anywhere between *out* and *path*."""
    try:
        rel = path.relative_to(out)
    except ValueError as exc:
        raise OSError(f"cache path escapes {out}: {path}") from exc
    cur = out
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise OSError(f"refusing to follow symlink under {out}: {rel}")
    if not is_within_directory(path, out):
        raise OSError(f"cache path escapes {out}: {rel}")


def _load_cache(path: Path, out: Path | None = None) -> dict[str, dict[str, Any]]:
    if out is not None:
        _check_safe_cache_path(path, out)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.debug(
            "ignoring unreadable docs enrich cache %s: %s", path, exc, exc_info=True
        )
        return {}
    if not isinstance(raw, dict) or raw.get("version") != ENRICH_VERSION:
        return {}
    entries = raw.get("entries")
    return dict(entries) if isinstance(entries, dict) else {}


def _save_cache(
    path: Path, entries: dict[str, dict[str, Any]], out: Path | None = None
) -> None:
    if out is not None:
        _check_safe_cache_path(path, out)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": ENRICH_VERSION, "entries": entries}
    atomic_write.write_text(
        path, json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    )


def _clean_text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit].rstrip()


def _cached_enrichment(
    entry: Any, expected_key: str, engine: str, model: str | None
) -> MemberEnrichment | None:
    if not isinstance(entry, dict) or entry.get("key") != expected_key:
        return None
    raw_summary = entry.get("summary")
    raw_rules = entry.get("rules")
    if not isinstance(raw_summary, str) or not isinstance(raw_rules, dict):
        return None
    summary = _clean_text(raw_summary, MAX_SUMMARY_CHARS)
    rules: dict[int, str] = {}
    for k, v in raw_rules.items():
        cleaned = _clean_text(v, MAX_RULE_CHARS)
        if cleaned:
            try:
                rules[int(k)] = cleaned
            except ValueError:
                continue
    if not summary and not rules:
        return None
    return MemberEnrichment(summary=summary, rules=rules, engine=engine, model=model)


def _member_key(member: Member) -> str:
    """Unique identifier for *member* in prompts and cache entries:
    ``member.path`` for normal files, ``path#NAME`` for synthetic secondary
    jobs split out of a multi-job JCL file."""
    return f"{member.path}#{member.name}" if member.synthetic else member.path


def _member_digest(book: Book, member: Member) -> str:
    lines = [
        f"### {_member_key(member)}",
        f"- Name: {member.name} ({member.language} {member.kind})",
    ]
    if book.root is not None:
        header = purpose(book.root, member.path, member.language, member.name)
        if header:
            lines.append(f"- Header comment: {header}")
    summary = book.summaries.get(member.id, "")
    if summary:
        lines.append(f"- Scan summary: {summary}")
    calls = sorted({lnk.target for lnk in book.out[member.id] if lnk.type == "calls"})
    if calls:
        lines.append(f"- Calls: {', '.join(calls[:15])}")
    callers = sorted(
        {
            book.members[lnk.source].name
            for lnk in book.into[member.id]
            if lnk.type == "calls" and lnk.source in book.members
        }
    )
    if callers:
        lines.append(f"- Called by: {', '.join(callers[:15])}")
    data_names = sorted(
        {
            f"{lnk.target} ({use[1]})"
            for lnk in book.out[member.id]
            if (use := data_use(lnk)) is not None
        }
    )
    if data_names:
        lines.append(f"- Data: {', '.join(data_names[:15])}")
    if member.kind == "job":
        steps = [
            f"{r.link.detail.get('step', '')}={r.link.target}"
            for r in book.runs(member.id)[:15]
        ]
        if steps:
            lines.append(f"- Steps: {', '.join(steps)}")
    rules = book.rules.get(member.id, [])[:MAX_RULES_PER_MEMBER]
    if rules:
        lines.append("- Business rules:")
        for idx, rule in enumerate(rules):
            where = rule.get("paragraph") or ""
            loc = f"line {rule['line']}" if rule.get("line") else ""
            meta = ", ".join(p for p in (rule.get("kind", ""), loc, where) if p)
            lines.append(f"  [{idx}] ({meta}): {rule.get('text', '')}")
    return "\n".join(lines)


def _truncate_digest(text: str, budget: int) -> str:
    if len(text) <= budget:
        return text
    cutoff = max(0, budget - 20)
    return text[:cutoff].rstrip() + "\n... (truncated)"


def _chunk_by_budget(
    members: list[Member],
    digests: dict[int, str],
    size: int,
    budget: int,
) -> list[list[Member]]:
    step = max(1, size)
    batches: list[list[Member]] = []
    cur: list[Member] = []
    cur_chars = 0
    for member in members:
        block_len = min(len(digests[member.id]), budget) + 2
        if cur and (len(cur) >= step or cur_chars + block_len > budget):
            batches.append(cur)
            cur = []
            cur_chars = 0
        cur.append(member)
        cur_chars += block_len
    if cur:
        batches.append(cur)
    return batches


def _extract_rule_enrichment(raw_rules: Any, count: int) -> dict[int, str]:
    if not isinstance(raw_rules, list):
        return {}
    rules_map: dict[int, str] = {}
    for row in raw_rules:
        if not isinstance(row, dict):
            continue
        idx = row.get("index")
        if isinstance(idx, bool) or not isinstance(idx, int) or not 0 <= idx < count:
            continue
        plain = _clean_text(row.get("plain"), MAX_RULE_CHARS)
        if plain:
            rules_map[idx] = plain
    return rules_map


def _pick_member(
    path: str,
    by_key: dict[str, Member],
    fallbacks: dict[str, list[Member]],
    applied: set[int],
) -> Member | None:
    member = by_key.get(path)
    if member is not None and member.id not in applied:
        return member
    for cand in fallbacks.get(path, ()):
        if cand.id not in applied:
            return cand
    return member


def _apply_batch(
    data: dict[str, Any],
    by_path: dict[str, Member],
    book: Book,
    engine: str,
    model: str | None,
    cache: dict[str, dict[str, Any]],
    report: EnrichReport,
    keys: dict[int, str] | None = None,
    fallbacks: dict[str, list[Member]] | None = None,
) -> int:
    rows = data.get("members")
    if not isinstance(rows, list):
        return 0
    added = 0
    applied: set[int] = set()
    by_raw = fallbacks or {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        path = str(row.get("path") or "").strip()
        member = _pick_member(path, by_path, by_raw, applied)
        if member is None:
            report.rejected_paths.append(path)
            continue
        summary = _clean_text(row.get("summary"), MAX_SUMMARY_CHARS)
        member_rules = book.rules.get(member.id, [])[:MAX_RULES_PER_MEMBER]
        rules_map = _extract_rule_enrichment(row.get("rules"), len(member_rules))
        if not summary and not rules_map:
            continue
        applied.add(member.id)
        enrichment = MemberEnrichment(
            summary=summary, rules=rules_map, engine=engine, model=model
        )
        book.enrichments[member.id] = enrichment
        key = (
            keys[member.id]
            if keys is not None and member.id in keys
            else _cache_key(
                member, _member_digest(book, member), member_rules, engine, model
            )
        )
        cache[_member_key(member)] = {
            "key": key,
            "summary": summary,
            "rules": {str(k): v for k, v in rules_map.items()},
            "engine": engine,
            "model": model,
        }
        report.enriched += 1
        added += 1
    return added


def _batch_fallbacks(batch: list[Member]) -> dict[str, list[Member]]:
    grouped: dict[str, list[Member]] = {}
    for member in batch:
        grouped.setdefault(member.path, []).append(member)
    return grouped


def enrich_book(
    book: Book,
    out: Path,
    repo: Path,
    config: AIConfig,
    *,
    use_cache: bool = True,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> EnrichReport:
    """Populate ``book.enrichments`` for paged programs and jobs via AI CLI."""
    targets = sorted(
        [*book.paged("programs"), *book.paged("jobs")],
        key=lambda m: (m.path, m.synthetic, m.name),
    )
    if not targets:
        return EnrichReport(engine=config.engine, model=config.model)
    cache_path = out / CACHE_FILE
    _check_safe_cache_path(cache_path, out)
    engine, command = resolve_cli(config, repo=repo)
    report = EnrichReport(engine=engine, model=config.model)
    cache = _load_cache(cache_path, out=out) if use_cache else {}
    digests = {m.id: _member_digest(book, m) for m in targets}
    keys: dict[int, str] = {}
    pending: list[Member] = []
    for member in targets:
        rules = book.rules.get(member.id, [])[:MAX_RULES_PER_MEMBER]
        key = _cache_key(member, digests[member.id], rules, engine, config.model)
        keys[member.id] = key
        hit = _cached_enrichment(
            cache.get(_member_key(member)), key, engine, config.model
        )
        if hit is not None:
            book.enrichments[member.id] = hit
            report.cached += 1
        else:
            pending.append(member)
    budget = prompt_budget(engine)
    for batch in _chunk_by_budget(pending, digests, batch_size, budget):
        prompt = "\n\n".join(_truncate_digest(digests[m.id], budget) for m in batch)
        result = run_structured(
            StructuredRequest(
                prompt=prompt,
                instructions=_ENRICH_INSTRUCTIONS,
                schema=ENRICH_SCHEMA,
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
        if _apply_batch(
            result.data,
            {_member_key(m): m for m in batch},
            book,
            engine,
            config.model,
            cache,
            report,
            keys=keys,
            fallbacks=_batch_fallbacks(batch),
        ):
            _save_cache(cache_path, cache, out=out)
    if pending:
        live_keys = {_member_key(m) for m in targets}
        pruned = {p: v for p, v in cache.items() if p in live_keys}
        _save_cache(cache_path, pruned, out=out)
    return report
