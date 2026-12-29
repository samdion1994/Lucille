"""Offline, deterministic COBOL comprehension eval dataset generator and scorer.

Generates ground-truth Q&A items directly from Lucille's static COBOL analyzers
(zero LLM calls, zero network, byte-deterministic output) and scores predicted
answers offline with exact-match, set precision/recall/F1, per-category
breakdowns, macro averages, unanswered/hallucinated counts, and per-item diffs.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille import __version__
from lucille.cobol.api import (
    LEADING_SENTENCES_NODE,
    ROLE_CONDITION,
    ROLE_WRITE,
    SOURCE_SUFFIXES,
    CodebaseGraphBuilder,
    ComplexityAnalyzer,
    DeadCodeAnalyzer,
    ProgramContext,
    ProgramFlowAnalyzer,
    XrefAnalyzer,
    compute_program_data_items,
    parse_cobol,
    parse_cobol_with_expansion,
)
from lucille.core.caveats import classify_caveat
from lucille.core.discovery import iter_sources
from lucille.core.lines import split_source_lines
from lucille.core.paths import is_within_directory
from lucille.core.source_io import SourceDecodeError, read_source

__all__ = [
    "ANSWER_EXACT_SCALAR",
    "ANSWER_STRUCTURED",
    "ANSWER_SYMBOL_SET",
    "CategoryScore",
    "EVAL_CATEGORIES",
    "EVAL_SCHEMA_VERSION",
    "EvalDataset",
    "EvalItem",
    "EvalScoreReport",
    "ItemScoreDiff",
    "generate_eval_dataset",
    "load_eval_dataset",
    "load_eval_predictions",
    "score_eval_predictions",
]

EVAL_SCHEMA_VERSION = 1

EVAL_CATEGORIES: tuple[str, ...] = (
    "callers",
    "dead_code",
    "field_usage",
    "record_layout",
    "complexity",
    "calls",
)

ANSWER_SYMBOL_SET = "symbol_set"
ANSWER_EXACT_SCALAR = "exact_scalar"
ANSWER_STRUCTURED = "structured"

_CONTROL_TRANSFER_EDGE_TYPES: frozenset[str] = frozenset(
    {
        "PERFORM",
        "GOTO",
        "GOTO_DEPENDING",
        "SORT_INPUT_PROCEDURE",
        "SORT_OUTPUT_PROCEDURE",
        "MERGE_OUTPUT_PROCEDURE",
        "XML_PROCESSING_PROCEDURE",
        "ALTER",
        "CICS_HANDLE",
        "SQL_WHENEVER",
    }
)

_READ_ROLES: frozenset[str] = frozenset({"read", ROLE_CONDITION})


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


def _coerce_int(value: Any, *, default: int, field_name: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise ValueError(f"dataset '{field_name}' field must be an integer")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"dataset '{field_name}' field must be an integer") from exc


def _coerce_str_list(value: Any, *, field_name: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"'{field_name}' field must be a list")
    return [str(entry) for entry in value]


@dataclass(frozen=True)
class EvalItem:
    """One deterministic ground-truth comprehension question and expected answer."""

    id: str
    program: str
    source_file: str
    category: str
    subject: str
    question: str
    answer_kind: str
    expected: Any
    evidence: list[str] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "program": self.program,
            "source_file": self.source_file,
            "category": self.category,
            "subject": self.subject,
            "question": self.question,
            "answer_kind": self.answer_kind,
            "expected": self.expected,
            "evidence": list(self.evidence),
            "caveats": list(self.caveats),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> EvalItem:
        if not isinstance(data, Mapping):
            raise ValueError(
                f"each dataset item must be a JSON object, got {type(data).__name__}"
            )
        for required in ("id", "category", "expected"):
            if required not in data:
                raise ValueError(f"dataset item missing required field {required!r}")
        item_id = str(data["id"])
        category = str(data["category"])
        expected = data["expected"]
        raw_kind = data.get("answer_kind")
        answer_kind = (
            str(raw_kind)
            if isinstance(raw_kind, str) and raw_kind
            else _infer_answer_kind(expected)
        )
        return cls(
            id=item_id,
            program=str(data.get("program", "")),
            source_file=str(data.get("source_file", "")),
            category=category,
            subject=str(data.get("subject", "")),
            question=str(data.get("question", "")),
            answer_kind=answer_kind,
            expected=expected,
            evidence=_coerce_str_list(data.get("evidence"), field_name="evidence"),
            caveats=_coerce_str_list(data.get("caveats"), field_name="caveats"),
        )


@dataclass
class EvalDataset:
    """A generated offline COBOL comprehension evaluation dataset."""

    repo: str
    categories: list[str]
    programs_analyzed: int
    items: list[EvalItem] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)
    schema_version: int = EVAL_SCHEMA_VERSION
    lucille_version: str = __version__

    def to_dict(self) -> dict[str, Any]:
        by_category: dict[str, int] = {}
        for item in self.items:
            by_category[item.category] = by_category.get(item.category, 0) + 1
        return {
            "schema_version": self.schema_version,
            "lucille_version": self.lucille_version,
            "repo": self.repo,
            "categories": list(self.categories),
            "programs_analyzed": self.programs_analyzed,
            "item_count": len(self.items),
            "counts_by_category": dict(sorted(by_category.items())),
            "caveats": list(self.caveats),
            "items": [item.to_dict() for item in self.items],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2) + "\n"

    def to_jsonl(self) -> str:
        if not self.items:
            return ""
        return (
            "\n".join(
                json.dumps(item.to_dict(), sort_keys=False) for item in self.items
            )
            + "\n"
        )

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> EvalDataset:
        if not isinstance(data, Mapping):
            raise ValueError(
                f"eval dataset must be a JSON object, got {type(data).__name__}"
            )
        raw_items = data.get("items", [])
        if not isinstance(raw_items, list):
            raise ValueError("dataset 'items' field must be a list")
        items = [EvalItem.from_dict(entry) for entry in raw_items]
        raw_categories = data.get("categories")
        categories = (
            [str(c) for c in raw_categories]
            if isinstance(raw_categories, list)
            else sorted({item.category for item in items})
        )
        return cls(
            repo=str(data.get("repo", "")),
            categories=categories,
            programs_analyzed=_coerce_int(
                data.get("programs_analyzed"),
                default=0,
                field_name="programs_analyzed",
            ),
            items=items,
            caveats=_coerce_str_list(data.get("caveats"), field_name="caveats"),
            schema_version=_coerce_int(
                data.get("schema_version"),
                default=EVAL_SCHEMA_VERSION,
                field_name="schema_version",
            ),
            lucille_version=str(data.get("lucille_version", __version__)),
        )


@dataclass(frozen=True)
class ItemScoreDiff:
    """Scoring result and expected-vs-predicted diff for one eval item."""

    id: str
    category: str
    program: str
    subject: str
    answer_kind: str
    answered: bool
    exact_match: bool
    score: float
    precision: float
    recall: float
    f1: float
    expected: Any
    predicted: Any
    missing: list[str] = field(default_factory=list)
    hallucinated: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "category": self.category,
            "program": self.program,
            "subject": self.subject,
            "answer_kind": self.answer_kind,
            "answered": self.answered,
            "exact_match": self.exact_match,
            "score": round(self.score, 4),
            "precision": round(self.precision, 4),
            "recall": round(self.recall, 4),
            "f1": round(self.f1, 4),
            "expected": self.expected,
            "predicted": self.predicted,
            "missing": list(self.missing),
            "hallucinated": list(self.hallucinated),
        }


@dataclass(frozen=True)
class CategoryScore:
    """Aggregated scoring metrics for one eval category."""

    category: str
    total: int
    answered: int
    unanswered: int
    exact_matches: int
    exact_match_rate: float
    precision: float
    recall: float
    f1: float
    hallucinated_count: int
    hallucinated_items: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "total": self.total,
            "answered": self.answered,
            "unanswered": self.unanswered,
            "exact_matches": self.exact_matches,
            "exact_match_rate": round(self.exact_match_rate, 4),
            "precision": round(self.precision, 4),
            "recall": round(self.recall, 4),
            "f1": round(self.f1, 4),
            "hallucinated_count": self.hallucinated_count,
            "hallucinated_items": self.hallucinated_items,
        }


@dataclass
class EvalScoreReport:
    """Offline evaluation scorecard comparing predictions against ground truth."""

    total_items: int
    answered_count: int
    unanswered_count: int
    exact_match_count: int
    exact_match_rate: float
    micro_precision: float
    micro_recall: float
    micro_f1: float
    macro_exact_match: float
    macro_precision: float
    macro_recall: float
    macro_f1: float
    hallucinated_count: int
    hallucinated_items: int
    unknown_prediction_ids: list[str] = field(default_factory=list)
    by_category: list[CategoryScore] = field(default_factory=list)
    items: list[ItemScoreDiff] = field(default_factory=list)
    schema_version: int = EVAL_SCHEMA_VERSION

    @property
    def diffs(self) -> list[ItemScoreDiff]:
        """Items whose predicted answer did not exactly match ground truth."""
        return [item for item in self.items if not item.exact_match]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "summary": {
                "total_items": self.total_items,
                "answered_count": self.answered_count,
                "unanswered_count": self.unanswered_count,
                "exact_match_count": self.exact_match_count,
                "exact_match_rate": round(self.exact_match_rate, 4),
                "micro_precision": round(self.micro_precision, 4),
                "micro_recall": round(self.micro_recall, 4),
                "micro_f1": round(self.micro_f1, 4),
                "macro_exact_match": round(self.macro_exact_match, 4),
                "macro_precision": round(self.macro_precision, 4),
                "macro_recall": round(self.macro_recall, 4),
                "macro_f1": round(self.macro_f1, 4),
                "hallucinated_count": self.hallucinated_count,
                "hallucinated_items": self.hallucinated_items,
                "unknown_prediction_count": len(self.unknown_prediction_ids),
            },
            "unknown_prediction_ids": list(self.unknown_prediction_ids),
            "by_category": [cat.to_dict() for cat in self.by_category],
            "diffs": [diff.to_dict() for diff in self.diffs],
            "items": [item.to_dict() for item in self.items],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2) + "\n"

    def to_text(self) -> str:
        lines = [
            "lu bench eval -- scorecard",
            (
                f"Items: {self.total_items} | Answered: {self.answered_count} | "
                f"Unanswered: {self.unanswered_count} | "
                f"Exact match: {self.exact_match_count}/{self.total_items} "
                f"({self.exact_match_rate * 100:.1f}%)"
            ),
            (
                f"Micro: P={self.micro_precision:.4f} R={self.micro_recall:.4f} "
                f"F1={self.micro_f1:.4f}"
            ),
            (
                f"Macro: EM={self.macro_exact_match:.4f} "
                f"P={self.macro_precision:.4f} R={self.macro_recall:.4f} "
                f"F1={self.macro_f1:.4f}"
            ),
            (
                f"Hallucinated: {self.hallucinated_count} "
                f"({self.hallucinated_items} item(s), "
                f"{len(self.unknown_prediction_ids)} unknown id(s))"
            ),
        ]
        if self.by_category:
            lines.extend(["", "By category:"])
            for cat in self.by_category:
                lines.append(
                    f"  {cat.category:<14} n={cat.total:<4} "
                    f"em={cat.exact_match_rate * 100:>5.1f}%  "
                    f"P={cat.precision:.3f} R={cat.recall:.3f} F1={cat.f1:.3f}  "
                    f"unanswered={cat.unanswered} hallucinated={cat.hallucinated_count}"
                )
        mismatches = self.diffs
        if mismatches:
            lines.extend(["", f"Diffs ({len(mismatches)} mismatch(es)):"])
            for diff in mismatches:
                status = "unanswered" if not diff.answered else f"F1={diff.f1:.3f}"
                lines.append(
                    f"  - [{diff.category}] {diff.id} ({status}): "
                    f"expected={diff.expected!r} predicted={diff.predicted!r}"
                )
                if diff.missing:
                    lines.append(f"      missing: {', '.join(diff.missing)}")
                if diff.hallucinated:
                    lines.append(f"      hallucinated: {', '.join(diff.hallucinated)}")
        return "\n".join(lines) + "\n"

    def to_markdown(self) -> str:
        lines = [
            "# COBOL Reading Eval Scorecard",
            "",
            "| Metric | Value |",
            "|---|---|",
            f"| Total items | {self.total_items} |",
            f"| Answered | {self.answered_count} |",
            f"| Unanswered | {self.unanswered_count} |",
            (
                f"| Exact match | {self.exact_match_count}/{self.total_items} "
                f"({self.exact_match_rate * 100:.1f}%) |"
            ),
            f"| Micro P / R / F1 | {self.micro_precision:.4f} / {self.micro_recall:.4f} / {self.micro_f1:.4f} |",
            (
                f"| Macro EM / P / R / F1 | {self.macro_exact_match:.4f} / "
                f"{self.macro_precision:.4f} / {self.macro_recall:.4f} / {self.macro_f1:.4f} |"
            ),
            (
                f"| Hallucinated | {self.hallucinated_count} "
                f"({self.hallucinated_items} item(s), "
                f"{len(self.unknown_prediction_ids)} unknown id(s)) |"
            ),
        ]
        if self.by_category:
            lines.extend(
                [
                    "",
                    "## By Category",
                    "",
                    "| Category | Items | Exact Match | Precision | Recall | F1 | Unanswered | Hallucinated |",
                    "|---|---:|---:|---:|---:|---:|---:|---:|",
                ]
            )
            for cat in self.by_category:
                lines.append(
                    f"| `{cat.category}` | {cat.total} | "
                    f"{cat.exact_match_rate * 100:.1f}% | "
                    f"{cat.precision:.4f} | {cat.recall:.4f} | {cat.f1:.4f} | "
                    f"{cat.unanswered} | {cat.hallucinated_count} |"
                )
        mismatches = self.diffs
        if mismatches:
            lines.extend(["", f"## Item Diffs ({len(mismatches)})", ""])
            for diff in mismatches:
                status = "unanswered" if not diff.answered else f"F1={diff.f1:.3f}"
                lines.append(
                    f"- **`{diff.id}`** (`{diff.category}`, {status}): "
                    f"expected `{json.dumps(diff.expected)}`, "
                    f"predicted `{json.dumps(diff.predicted)}`"
                )
        return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Internal program bundle for generation
# ---------------------------------------------------------------------------


@dataclass
class _AnalyzedProgram:
    program: str
    source_file: str
    abs_path: str
    ast: Any
    context: ProgramContext
    parse_caveats: list[str]
    proc_line: int


def _make_item_id(source_file: str, program: str, category: str, subject: str) -> str:
    payload = f"{source_file}|{program}|{category}|{subject}".encode()
    digest = hashlib.sha256(payload).hexdigest()[:8]
    return f"{category}:{program}:{digest}"


def _normalize_categories(categories: Sequence[str] | None) -> list[str]:
    if categories is None:
        return list(EVAL_CATEGORIES)
    requested: set[str] = set()
    for raw in categories:
        for part in raw.split(","):
            name = part.strip().lower()
            if not name:
                continue
            if name not in EVAL_CATEGORIES:
                valid = ", ".join(EVAL_CATEGORIES)
                raise ValueError(
                    f"unknown eval category {name!r}; expected one of: {valid}"
                )
            requested.add(name)
    if not requested:
        raise ValueError("at least one eval category must be selected")
    return [cat for cat in EVAL_CATEGORIES if cat in requested]


def _format_evidence(source_file: str, lines: Iterable[int | None]) -> list[str]:
    valid_lines = sorted({int(ln) for ln in lines if ln is not None and int(ln) > 0})
    return [f"{source_file}:{ln}" for ln in valid_lines]


def _dedupe_strings(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in values:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _program_name_for(ast: Any, path: Path) -> str:
    declared = str(getattr(ast, "program_name", "") or "").strip().upper()
    if declared and declared != "UNKNOWN":
        return declared
    return path.stem.upper() or "UNKNOWN"


def _procedure_division_line(ast: Any) -> int:
    proc = getattr(ast, "procedure_division", None)
    loc = getattr(proc, "location", None) if proc is not None else None
    line = getattr(loc, "line", None)
    return int(line) if isinstance(line, int) and line > 0 else 1


def _parse_single_program(
    path: Path,
    repo_root: Path,
    copybook_paths: list[str],
    repo_caveats: list[str],
) -> _AnalyzedProgram | None:
    rel_path = path.relative_to(repo_root).as_posix()
    try:
        source_text = read_source(path)
    except (OSError, SourceDecodeError) as exc:
        repo_caveats.append(f"{rel_path}: failed to read source ({exc})")
        return None

    # Validate consistent line splitting without mutating parser input.
    _ = split_source_lines(source_text)

    if copybook_paths:
        result = parse_cobol_with_expansion(
            source_code=source_text,
            filename=str(path),
            copybook_paths=copybook_paths,
            skip_missing_copybooks=True,
        )
    else:
        result = parse_cobol(source=source_text, filename=str(path))

    ast = getattr(result, "ast", None)
    divisions = getattr(ast, "divisions", None) if ast is not None else None
    if ast is None or not divisions:
        repo_caveats.append(f"{rel_path}: no COBOL divisions parsed")
        return None

    parse_caveats: list[str] = []
    errors = getattr(result, "errors", None) or []
    if errors:
        parse_caveats.append(
            f"{rel_path}: parsed with {len(errors)} syntax error(s); results may be partial"
        )
    program = _program_name_for(ast, path)
    return _AnalyzedProgram(
        program=program,
        source_file=rel_path,
        abs_path=str(path),
        ast=ast,
        context=ProgramContext(ast),
        parse_caveats=parse_caveats,
        proc_line=_procedure_division_line(ast),
    )


# ---------------------------------------------------------------------------
# Per-category ground-truth extractors
# ---------------------------------------------------------------------------


def _extract_callers_items(
    analyzed: _AnalyzedProgram,
    graph: Any,
    call_sites_by_target: Mapping[str, list[str]],
    cross_program_caveats: Sequence[str] = (),
) -> list[EvalItem]:
    items: list[EvalItem] = []
    flow = ProgramFlowAnalyzer().analyze(analyzed.context)
    node_map = {node.key: node for node in flow.nodes}
    callers_by_target: dict[str, set[str]] = {}
    lines_by_target: dict[str, list[int | None]] = {}

    for edge in flow.edges:
        if edge.edge_type.value not in _CONTROL_TRANSFER_EDGE_TYPES:
            continue
        if edge.source not in node_map or edge.target not in node_map:
            continue
        if edge.target == LEADING_SENTENCES_NODE:
            continue
        callers_by_target.setdefault(edge.target, set()).add(edge.source)
        lines_by_target.setdefault(edge.target, []).append(edge.location.line)

    caveats = _dedupe_strings([*analyzed.parse_caveats, *flow.caveats])
    for target in sorted(callers_by_target):
        callers = sorted(callers_by_target[target])
        target_node = node_map[target]
        evidence = _format_evidence(
            analyzed.source_file,
            [*lines_by_target[target], target_node.location.line],
        )
        items.append(
            EvalItem(
                id=_make_item_id(
                    analyzed.source_file, analyzed.program, "callers", target
                ),
                program=analyzed.program,
                source_file=analyzed.source_file,
                category="callers",
                subject=target,
                question=(
                    f"In program {analyzed.program} ({analyzed.source_file}), "
                    f"which paragraphs or sections directly transfer control to {target}?"
                ),
                answer_kind=ANSWER_SYMBOL_SET,
                expected=callers,
                evidence=evidence,
                caveats=list(caveats),
            )
        )

    if graph is not None:
        prog_callers = graph.callers_of(analyzed.program)
        if prog_callers:
            subject = f"PROGRAM:{analyzed.program}"
            evidence = sorted(set(call_sites_by_target.get(analyzed.program, [])))
            if not evidence:
                evidence = [f"{analyzed.source_file}:1"]
            prog_caveats = _dedupe_strings(
                [*analyzed.parse_caveats, *cross_program_caveats]
            )
            items.append(
                EvalItem(
                    id=_make_item_id(
                        analyzed.source_file, analyzed.program, "callers", subject
                    ),
                    program=analyzed.program,
                    source_file=analyzed.source_file,
                    category="callers",
                    subject=subject,
                    question=(
                        f"Across the repository, which programs invoke program "
                        f"{analyzed.program} via CALL, EXEC CICS LINK, or EXEC CICS XCTL?"
                    ),
                    answer_kind=ANSWER_SYMBOL_SET,
                    expected=prog_callers,
                    evidence=evidence,
                    caveats=prog_caveats,
                )
            )
    return items


def _extract_dead_code_items(analyzed: _AnalyzedProgram) -> list[EvalItem]:
    report = DeadCodeAnalyzer().analyze(analyzed.ast)
    if report.total_procedures == 0:
        return []
    dead_names = sorted(
        {item.qualified_name or item.name for item in report.dead_items}
    )
    evidence = _format_evidence(
        analyzed.source_file,
        [item.location.line for item in report.dead_items],
    )
    if not evidence:
        evidence = [f"{analyzed.source_file}:{analyzed.proc_line}"]
    caveats = _dedupe_strings([*analyzed.parse_caveats, *report.caveats])
    return [
        EvalItem(
            id=_make_item_id(
                analyzed.source_file, analyzed.program, "dead_code", analyzed.program
            ),
            program=analyzed.program,
            source_file=analyzed.source_file,
            category="dead_code",
            subject=analyzed.program,
            question=(
                f"In program {analyzed.program} ({analyzed.source_file}), "
                f"which paragraphs or sections are unreachable (dead code)?"
            ),
            answer_kind=ANSWER_SYMBOL_SET,
            expected=dead_names,
            evidence=evidence,
            caveats=caveats,
        )
    ]


def _extract_field_usage_items(analyzed: _AnalyzedProgram) -> list[EvalItem]:
    xref = XrefAnalyzer().analyze(analyzed.context)
    duplicates = {name.upper() for name in xref.duplicate_declarations}
    caveats = _dedupe_strings([*analyzed.parse_caveats, *xref.caveats])
    candidates: list[tuple[int, str, EvalItem]] = []

    for entry in xref.entries:
        if entry.kind != "data-item" or entry.name.upper() == "FILLER":
            continue
        if entry.name.upper() in duplicates and not entry.qualified_name:
            continue
        display_name = entry.qualified_name or entry.name
        def_line = entry.definition.line if entry.definition else None

        write_refs = [r for r in entry.references if r.role == ROLE_WRITE and r.context]
        if write_refs:
            writers = sorted({str(r.context).upper() for r in write_refs})
            subject = f"{display_name}:writers"
            evidence = _format_evidence(
                analyzed.source_file,
                [def_line, *(r.location.line for r in write_refs)],
            )
            candidates.append(
                (
                    -len(writers),
                    subject,
                    EvalItem(
                        id=_make_item_id(
                            analyzed.source_file,
                            analyzed.program,
                            "field_usage",
                            subject,
                        ),
                        program=analyzed.program,
                        source_file=analyzed.source_file,
                        category="field_usage",
                        subject=subject,
                        question=(
                            f"In program {analyzed.program} ({analyzed.source_file}), "
                            f"which paragraphs or sections write to data item {display_name}?"
                        ),
                        answer_kind=ANSWER_SYMBOL_SET,
                        expected=writers,
                        evidence=evidence,
                        caveats=list(caveats),
                    ),
                )
            )

        read_refs = [r for r in entry.references if r.role in _READ_ROLES and r.context]
        if read_refs:
            readers = sorted({str(r.context).upper() for r in read_refs})
            subject = f"{display_name}:readers"
            evidence = _format_evidence(
                analyzed.source_file,
                [def_line, *(r.location.line for r in read_refs)],
            )
            candidates.append(
                (
                    -len(readers),
                    subject,
                    EvalItem(
                        id=_make_item_id(
                            analyzed.source_file,
                            analyzed.program,
                            "field_usage",
                            subject,
                        ),
                        program=analyzed.program,
                        source_file=analyzed.source_file,
                        category="field_usage",
                        subject=subject,
                        question=(
                            f"In program {analyzed.program} ({analyzed.source_file}), "
                            f"which paragraphs or sections read or test data item {display_name}?"
                        ),
                        answer_kind=ANSWER_SYMBOL_SET,
                        expected=readers,
                        evidence=evidence,
                        caveats=list(caveats),
                    ),
                )
            )

    candidates.sort(key=lambda row: (row[0], row[1]))
    return [row[2] for row in candidates]


def _definition_lines_by_item(analyzed: _AnalyzedProgram) -> dict[str, int]:
    xref = XrefAnalyzer().analyze(analyzed.context)
    by_name: dict[str, int] = {}
    for entry in xref.entries:
        if entry.kind != "data-item" or entry.definition is None:
            continue
        line = entry.definition.line
        if entry.qualified_name:
            by_name.setdefault(entry.qualified_name.upper(), line)
        by_name.setdefault(entry.name.upper(), line)
    return by_name


def _layout_item_to_eval(
    analyzed: _AnalyzedProgram,
    entry: Mapping[str, Any],
    def_lines: Mapping[str, int],
    caveats: list[str],
) -> EvalItem | None:
    level = int(entry.get("level", 0))
    name = str(entry.get("name", ""))
    qualified = str(entry.get("qualified_name", name))
    byte_offset = entry.get("byte_offset")
    byte_length = int(entry.get("byte_length", 0))

    if (
        level in (66, 88)
        or name.upper() == "FILLER"
        or entry.get("offset_ambiguous")
        or entry.get("length_ambiguous")
        or byte_offset is None
        or byte_length <= 0
    ):
        return None

    line = def_lines.get(qualified.upper()) or def_lines.get(name.upper()) or 1
    evidence = [f"{analyzed.source_file}:{line}"]

    if level == 1 and bool(entry.get("is_group")):
        return EvalItem(
            id=_make_item_id(
                analyzed.source_file, analyzed.program, "record_layout", qualified
            ),
            program=analyzed.program,
            source_file=analyzed.source_file,
            category="record_layout",
            subject=qualified,
            question=(
                f"In program {analyzed.program} ({analyzed.source_file}), "
                f"what is the total byte length of record {qualified}?"
            ),
            answer_kind=ANSWER_EXACT_SCALAR,
            expected=byte_length,
            evidence=evidence,
            caveats=list(caveats),
        )

    if level > 1 and not bool(entry.get("is_group")):
        return EvalItem(
            id=_make_item_id(
                analyzed.source_file, analyzed.program, "record_layout", qualified
            ),
            program=analyzed.program,
            source_file=analyzed.source_file,
            category="record_layout",
            subject=qualified,
            question=(
                f"In program {analyzed.program} ({analyzed.source_file}), "
                f"what are the record-relative byte_offset and byte_length of field {qualified}?"
            ),
            answer_kind=ANSWER_STRUCTURED,
            expected={"byte_offset": int(byte_offset), "byte_length": byte_length},
            evidence=evidence,
            caveats=list(caveats),
        )
    return None


def _duplicate_layout_names(raw_items: Sequence[Mapping[str, Any]]) -> set[str]:
    counts: dict[str, int] = {}
    for entry in raw_items:
        name = str(entry.get("name", ""))
        if name.upper() == "FILLER":
            continue
        qualified = str(entry.get("qualified_name", name)).upper()
        counts[qualified] = counts.get(qualified, 0) + 1
    return {name for name, count in counts.items() if count > 1}


def _extract_record_layout_items(analyzed: _AnalyzedProgram) -> list[EvalItem]:
    data = compute_program_data_items(analyzed.ast)
    raw_items = data.get("items", [])
    if not raw_items:
        return []
    unresolved = [str(u) for u in data.get("unresolved", [])]
    caveats = _dedupe_strings([*analyzed.parse_caveats, *unresolved])
    def_lines = _definition_lines_by_item(analyzed)
    duplicates = _duplicate_layout_names(raw_items)
    items: list[EvalItem] = []
    seen_ids: set[str] = set()
    for entry in raw_items:
        qualified = str(entry.get("qualified_name", entry.get("name", ""))).upper()
        if qualified in duplicates:
            continue
        eval_item = _layout_item_to_eval(analyzed, entry, def_lines, caveats)
        if eval_item is not None and eval_item.id not in seen_ids:
            seen_ids.add(eval_item.id)
            items.append(eval_item)
    items.sort(key=lambda item: (item.answer_kind != ANSWER_EXACT_SCALAR, item.subject))
    return items


def _extract_complexity_items(analyzed: _AnalyzedProgram) -> list[EvalItem]:
    report = ComplexityAnalyzer().analyze(analyzed.context)
    paragraphs = [
        proc for proc in report.procedures if proc.procedure_type == "PARAGRAPH"
    ]
    if not paragraphs:
        return []

    non_trivial = [p for p in paragraphs if p.cyclomatic_complexity > 1]
    selected = non_trivial if non_trivial else [paragraphs[0]]
    selected.sort(
        key=lambda proc: (-proc.cyclomatic_complexity, proc.qualified_name or proc.name)
    )
    caveats = _dedupe_strings([*analyzed.parse_caveats, *report.caveats])
    items: list[EvalItem] = []
    for proc in selected:
        proc_name = proc.qualified_name or proc.name
        evidence = _format_evidence(analyzed.source_file, [proc.location.line])
        if not evidence:
            evidence = [f"{analyzed.source_file}:{analyzed.proc_line}"]
        items.append(
            EvalItem(
                id=_make_item_id(
                    analyzed.source_file, analyzed.program, "complexity", proc_name
                ),
                program=analyzed.program,
                source_file=analyzed.source_file,
                category="complexity",
                subject=proc_name,
                question=(
                    f"In program {analyzed.program} ({analyzed.source_file}), "
                    f"what is the McCabe cyclomatic complexity of paragraph {proc_name}?"
                ),
                answer_kind=ANSWER_EXACT_SCALAR,
                expected=int(proc.cyclomatic_complexity),
                evidence=evidence,
                caveats=list(caveats),
            )
        )
    return items


def _extract_calls_items(
    analyzed: _AnalyzedProgram,
    callees_by_file: Mapping[str, Sequence[str]],
) -> list[EvalItem]:
    flow = ProgramFlowAnalyzer().analyze(analyzed.context)
    callees = callees_by_file.get(analyzed.source_file, ())
    call_lines = [call.get("location", {}).get("line") for call in flow.external_calls]
    evidence = _format_evidence(analyzed.source_file, call_lines)
    if not evidence:
        evidence = [f"{analyzed.source_file}:{analyzed.proc_line}"]
    caveats = _dedupe_strings([*analyzed.parse_caveats, *flow.caveats])
    return [
        EvalItem(
            id=_make_item_id(
                analyzed.source_file, analyzed.program, "calls", analyzed.program
            ),
            program=analyzed.program,
            source_file=analyzed.source_file,
            category="calls",
            subject=analyzed.program,
            question=(
                f"Which external programs does {analyzed.program} ({analyzed.source_file}) "
                f"invoke via CALL, EXEC CICS LINK, or EXEC CICS XCTL?"
            ),
            answer_kind=ANSWER_SYMBOL_SET,
            expected=sorted(set(callees)),
            evidence=evidence,
            caveats=caveats,
        )
    ]


def _build_callees_by_file(
    analyzed_programs: Sequence[_AnalyzedProgram],
    graph: Any,
    cb_paths: Sequence[str],
) -> dict[str, list[str]]:
    """Resolve callees per source file so duplicate PROGRAM-IDs do not merge."""
    counts: dict[str, int] = {}
    for prog in analyzed_programs:
        counts[prog.program] = counts.get(prog.program, 0) + 1
    entry_map: dict[str, str] = {}
    if graph is not None:
        for edge in getattr(graph, "call_edges", ()):
            if getattr(edge, "entry", None):
                entry_map[str(edge.entry).upper()] = str(edge.callee)
    callees_by_file: dict[str, list[str]] = {}
    for prog in analyzed_programs:
        if counts.get(prog.program, 0) <= 1:
            callees_by_file[prog.source_file] = (
                graph.callees_of(prog.program) if graph is not None else []
            )
            continue
        single = CodebaseGraphBuilder(
            copybook_paths=list(cb_paths) or None,
            workers=1,
        ).build([prog.abs_path])
        callees_by_file[prog.source_file] = sorted(
            {entry_map.get(c.upper(), c) for c in single.callees_of(prog.program)}
        )
    return callees_by_file


_CROSS_PROGRAM_CAVEAT_KINDS: frozenset[str] = frozenset(
    {
        "unresolved-dynamic-call",
        "unresolved-copybook",
        "partial-parse",
        "dropped-statement",
    }
)


def _collect_call_info(
    programs: Sequence[_AnalyzedProgram],
    repo_caveats: Sequence[str] = (),
) -> tuple[dict[str, list[str]], list[str]]:
    sites: dict[str, list[str]] = {}
    cross_caveats: list[str] = list(repo_caveats)
    for prog in programs:
        cross_caveats.extend(prog.parse_caveats)
        flow = ProgramFlowAnalyzer().analyze(prog.context)
        for caveat in flow.caveats:
            if classify_caveat(caveat).kind in _CROSS_PROGRAM_CAVEAT_KINDS:
                cross_caveats.append(f"{prog.source_file}: {caveat}")
        for call in flow.external_calls:
            target = str(call.get("program", "")).strip().upper()
            line = call.get("location", {}).get("line")
            if target and isinstance(line, int) and line > 0:
                sites.setdefault(target, []).append(f"{prog.source_file}:{line}")
    return sites, _dedupe_strings(cross_caveats)


def _select_items_with_limit(
    by_category: Mapping[str, list[EvalItem]],
    selected_categories: Sequence[str],
    limit: int | None,
) -> list[EvalItem]:
    if limit is None:
        combined: list[EvalItem] = []
        for cat in selected_categories:
            combined.extend(by_category.get(cat, []))
        return combined

    # Round-robin across categories so small limits stay balanced across task types.
    chosen: list[EvalItem] = []
    offsets = dict.fromkeys(selected_categories, 0)
    while len(chosen) < limit:
        added_any = False
        for cat in selected_categories:
            bucket = by_category.get(cat, [])
            idx = offsets[cat]
            if idx < len(bucket):
                chosen.append(bucket[idx])
                offsets[cat] = idx + 1
                added_any = True
                if len(chosen) >= limit:
                    break
        if not added_any:
            break
    return chosen


def _collect_program_items(
    prog: _AnalyzedProgram,
    selected_set: frozenset[str],
    graph: Any,
    callees_by_file: Mapping[str, Sequence[str]],
    call_sites_by_target: Mapping[str, list[str]],
    cross_program_caveats: Sequence[str],
    by_category: dict[str, list[EvalItem]],
) -> None:
    if "callers" in selected_set:
        by_category["callers"].extend(
            _extract_callers_items(
                prog, graph, call_sites_by_target, cross_program_caveats
            )
        )
    if "dead_code" in selected_set:
        by_category["dead_code"].extend(_extract_dead_code_items(prog))
    if "field_usage" in selected_set:
        by_category["field_usage"].extend(_extract_field_usage_items(prog))
    if "record_layout" in selected_set:
        by_category["record_layout"].extend(_extract_record_layout_items(prog))
    if "complexity" in selected_set:
        by_category["complexity"].extend(_extract_complexity_items(prog))
    if "calls" in selected_set:
        by_category["calls"].extend(_extract_calls_items(prog, callees_by_file))


def generate_eval_dataset(
    repo_dir: str | Path,
    *,
    categories: Sequence[str] | None = None,
    limit: int | None = None,
    copybook_paths: Sequence[str | Path] = (),
) -> EvalDataset:
    """Generate a deterministic offline COBOL comprehension eval dataset."""
    repo_path = Path(repo_dir).resolve()
    if not repo_path.is_dir():
        raise ValueError(f"repository path is not a directory: {repo_dir}")
    if limit is not None and limit < 1:
        raise ValueError(f"limit must be a positive integer, got {limit}")

    selected_categories = _normalize_categories(categories)
    selected_set = frozenset(selected_categories)
    cb_paths = [str(Path(p)) for p in copybook_paths]

    files = [
        path
        for path in iter_sources([repo_path], suffixes=SOURCE_SUFFIXES)
        if is_within_directory(path, repo_path)
    ]
    repo_caveats: list[str] = []
    analyzed_programs: list[_AnalyzedProgram] = []
    for path in files:
        analyzed = _parse_single_program(path, repo_path, cb_paths, repo_caveats)
        if analyzed is not None:
            analyzed_programs.append(analyzed)

    graph: Any = None
    callees_by_file: dict[str, list[str]] = {}
    call_sites_by_target: dict[str, list[str]] = {}
    cross_program_caveats: list[str] = []
    if analyzed_programs and ({"callers", "calls"} & selected_set):
        builder = CodebaseGraphBuilder(
            copybook_paths=cb_paths or None,
            workers=1,
        )
        graph = builder.build([prog.abs_path for prog in analyzed_programs])
        if "calls" in selected_set:
            callees_by_file = _build_callees_by_file(analyzed_programs, graph, cb_paths)
        call_sites_by_target, cross_program_caveats = _collect_call_info(
            analyzed_programs, repo_caveats
        )

    by_category: dict[str, list[EvalItem]] = {cat: [] for cat in selected_categories}
    for prog in analyzed_programs:
        _collect_program_items(
            prog,
            selected_set,
            graph,
            callees_by_file,
            call_sites_by_target,
            cross_program_caveats,
            by_category,
        )

    items = _select_items_with_limit(by_category, selected_categories, limit)
    return EvalDataset(
        repo=str(repo_path),
        categories=selected_categories,
        programs_analyzed=len(analyzed_programs),
        items=items,
        caveats=_dedupe_strings(repo_caveats),
    )


# ---------------------------------------------------------------------------
# Loading datasets & predictions
# ---------------------------------------------------------------------------


def _infer_answer_kind(expected: Any) -> str:
    if isinstance(expected, list):
        return ANSWER_SYMBOL_SET
    if isinstance(expected, Mapping):
        return ANSWER_STRUCTURED
    return ANSWER_EXACT_SCALAR


def _parse_json_or_jsonl(text: str) -> Any:
    stripped = text.strip()
    if not stripped:
        return []
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        rows: list[Any] = []
        for idx, line in enumerate(split_source_lines(text), start=1):
            content = line.strip()
            if not content:
                continue
            try:
                rows.append(json.loads(content))
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid JSON on line {idx}: {exc.msg}") from exc
        return rows


def load_eval_dataset(path: str | Path) -> EvalDataset:
    """Load an EvalDataset from a JSON or JSONL file."""
    target = Path(path)
    text = target.read_text(encoding="utf-8")
    parsed = _parse_json_or_jsonl(text)
    if isinstance(parsed, Mapping):
        if "items" in parsed:
            return EvalDataset.from_dict(parsed)
        if "id" in parsed and "expected" in parsed:
            item = EvalItem.from_dict(parsed)
            return EvalDataset(
                repo="",
                categories=[item.category],
                programs_analyzed=1 if item.program else 0,
                items=[item],
            )
        return EvalDataset.from_dict(parsed)
    if isinstance(parsed, list):
        items = [EvalItem.from_dict(row) for row in parsed]
        return EvalDataset(
            repo="",
            categories=sorted({item.category for item in items}),
            programs_analyzed=len({item.program for item in items if item.program}),
            items=items,
        )
    raise ValueError(f"unsupported eval dataset payload in {target}")


_PRED_VALUE_KEYS: tuple[str, ...] = (
    "answer",
    "prediction",
    "predicted",
    "value",
    "expected",
)


def _extract_prediction_value(entry: Mapping[str, Any]) -> Any:
    for key in _PRED_VALUE_KEYS:
        if key in entry:
            return entry[key]
    return None


def _is_single_prediction_record(payload: Mapping[str, Any]) -> bool:
    item_id = payload.get("id")
    if not isinstance(item_id, str) or not item_id.strip():
        return False
    return len(payload) == 1 or any(key in payload for key in _PRED_VALUE_KEYS)


def _normalize_predictions_payload(payload: Any) -> dict[str, Any]:
    if isinstance(payload, Mapping):
        if "predictions" in payload:
            nested = payload["predictions"]
            if isinstance(nested, (Mapping, list)):
                return _normalize_predictions_payload(nested)
        if _is_single_prediction_record(payload):
            return {str(payload["id"]): _extract_prediction_value(payload)}
        return {str(k): v for k, v in payload.items()}
    if isinstance(payload, list):
        mapping: dict[str, Any] = {}
        for row in payload:
            if not isinstance(row, Mapping) or "id" not in row:
                raise ValueError(
                    "each prediction list entry must be an object with 'id'"
                )
            mapping[str(row["id"])] = _extract_prediction_value(row)
        return mapping
    raise ValueError("predictions must be a JSON object, array, or JSONL stream")


def load_eval_predictions(path: str | Path) -> dict[str, Any]:
    """Load prediction records from a JSON or JSONL file."""
    target = Path(path)
    text = target.read_text(encoding="utf-8")
    parsed = _parse_json_or_jsonl(text)
    return _normalize_predictions_payload(parsed)


# ---------------------------------------------------------------------------
# Scoring helpers
# ---------------------------------------------------------------------------


def _normalize_symbol_set(value: Any) -> set[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return set()
        parts = [p.strip().upper() for p in stripped.replace("\n", ",").split(",")]
        return {p for p in parts if p}
    if isinstance(value, (list, tuple, set, frozenset)):
        out: set[str] = set()
        for elem in value:
            text = str(elem).strip().upper()
            if text:
                out.add(text)
        return out
    return None


def _scalars_equal(expected: Any, predicted: Any) -> bool:
    if isinstance(expected, bool) or isinstance(predicted, bool):
        return (
            isinstance(expected, bool)
            and isinstance(predicted, bool)
            and expected is predicted
        )
    if isinstance(expected, (int, float)):
        if isinstance(predicted, (int, float)):
            return abs(float(expected) - float(predicted)) <= 1e-9
        if isinstance(predicted, str):
            try:
                return abs(float(expected) - float(predicted.strip())) <= 1e-9
            except ValueError:
                return False
        return False
    return str(expected).strip().upper() == str(predicted).strip().upper()


def _score_symbol_set(
    item: EvalItem,
    predicted: Any,
) -> ItemScoreDiff:
    expected_set = _normalize_symbol_set(item.expected) or set()
    pred_set = _normalize_symbol_set(predicted)
    if pred_set is None:
        return ItemScoreDiff(
            id=item.id,
            category=item.category,
            program=item.program,
            subject=item.subject,
            answer_kind=item.answer_kind,
            answered=predicted is not None,
            exact_match=False,
            score=0.0,
            precision=0.0,
            recall=0.0,
            f1=0.0,
            expected=sorted(expected_set),
            predicted=predicted,
            missing=sorted(expected_set),
            hallucinated=[] if predicted is None else [str(predicted)],
        )

    missing = sorted(expected_set - pred_set)
    hallucinated = sorted(pred_set - expected_set)
    exact = expected_set == pred_set

    if not expected_set and not pred_set:
        precision = recall = f1 = 1.0
    elif not expected_set or not pred_set:
        precision = recall = f1 = 0.0
    else:
        tp = len(expected_set & pred_set)
        precision = tp / len(pred_set)
        recall = tp / len(expected_set)
        f1 = (2.0 * precision * recall / (precision + recall)) if tp > 0 else 0.0

    return ItemScoreDiff(
        id=item.id,
        category=item.category,
        program=item.program,
        subject=item.subject,
        answer_kind=item.answer_kind,
        answered=True,
        exact_match=exact,
        score=f1,
        precision=precision,
        recall=recall,
        f1=f1,
        expected=sorted(expected_set),
        predicted=sorted(pred_set),
        missing=missing,
        hallucinated=hallucinated,
    )


def _score_exact_scalar(item: EvalItem, predicted: Any) -> ItemScoreDiff:
    is_unanswered = predicted is None or (
        isinstance(predicted, str) and not predicted.strip()
    )
    if is_unanswered:
        return ItemScoreDiff(
            id=item.id,
            category=item.category,
            program=item.program,
            subject=item.subject,
            answer_kind=item.answer_kind,
            answered=False,
            exact_match=False,
            score=0.0,
            precision=0.0,
            recall=0.0,
            f1=0.0,
            expected=item.expected,
            predicted=predicted,
            missing=[str(item.expected)],
            hallucinated=[],
        )

    matched = _scalars_equal(item.expected, predicted)
    val = 1.0 if matched else 0.0
    return ItemScoreDiff(
        id=item.id,
        category=item.category,
        program=item.program,
        subject=item.subject,
        answer_kind=item.answer_kind,
        answered=True,
        exact_match=matched,
        score=val,
        precision=val,
        recall=val,
        f1=val,
        expected=item.expected,
        predicted=predicted,
        missing=[] if matched else [str(item.expected)],
        hallucinated=[] if matched else [str(predicted)],
    )


def _score_structured(item: EvalItem, predicted: Any) -> ItemScoreDiff:
    expected_map = item.expected if isinstance(item.expected, Mapping) else {}
    if predicted is None or (isinstance(predicted, str) and not predicted.strip()):
        return ItemScoreDiff(
            id=item.id,
            category=item.category,
            program=item.program,
            subject=item.subject,
            answer_kind=item.answer_kind,
            answered=False,
            exact_match=False,
            score=0.0,
            precision=0.0,
            recall=0.0,
            f1=0.0,
            expected=dict(expected_map),
            predicted=predicted,
            missing=sorted(str(k) for k in expected_map),
            hallucinated=[],
        )

    if not isinstance(predicted, Mapping):
        return ItemScoreDiff(
            id=item.id,
            category=item.category,
            program=item.program,
            subject=item.subject,
            answer_kind=item.answer_kind,
            answered=True,
            exact_match=False,
            score=0.0,
            precision=0.0,
            recall=0.0,
            f1=0.0,
            expected=dict(expected_map),
            predicted=predicted,
            missing=sorted(str(k) for k in expected_map),
            hallucinated=[str(predicted)],
        )

    matched = 0
    missing: list[str] = []
    for key, exp_val in sorted(expected_map.items()):
        if key not in predicted:
            missing.append(str(key))
        elif _scalars_equal(exp_val, predicted[key]):
            matched += 1
        else:
            missing.append(f"{key}={exp_val}")

    extra_keys = sorted(str(k) for k in predicted if k not in expected_map)
    total_exp = len(expected_map)
    total_pred = len(predicted)
    precision = (
        (matched / total_pred) if total_pred else (1.0 if total_exp == 0 else 0.0)
    )
    recall = (matched / total_exp) if total_exp else (1.0 if total_pred == 0 else 0.0)
    f1 = (
        (2.0 * precision * recall / (precision + recall))
        if (precision + recall) > 0
        else 0.0
    )
    exact = (matched == total_exp) and (not extra_keys)

    return ItemScoreDiff(
        id=item.id,
        category=item.category,
        program=item.program,
        subject=item.subject,
        answer_kind=item.answer_kind,
        answered=True,
        exact_match=exact,
        score=f1,
        precision=precision,
        recall=recall,
        f1=f1,
        expected=dict(expected_map),
        predicted=dict(predicted),
        missing=missing,
        hallucinated=extra_keys,
    )


def _score_one_item(item: EvalItem, pred_map: Mapping[str, Any]) -> ItemScoreDiff:
    predicted = pred_map.get(item.id)
    if item.answer_kind == ANSWER_SYMBOL_SET:
        return _score_symbol_set(item, predicted)
    if item.answer_kind == ANSWER_STRUCTURED:
        return _score_structured(item, predicted)
    return _score_exact_scalar(item, predicted)


def _aggregate_category(category: str, rows: Sequence[ItemScoreDiff]) -> CategoryScore:
    total = len(rows)
    answered = sum(1 for r in rows if r.answered)
    exact_matches = sum(1 for r in rows if r.exact_match)
    hallucinated_count = sum(len(r.hallucinated) for r in rows)
    hallucinated_items = sum(1 for r in rows if r.hallucinated)
    denom = float(total) if total else 1.0
    return CategoryScore(
        category=category,
        total=total,
        answered=answered,
        unanswered=total - answered,
        exact_matches=exact_matches,
        exact_match_rate=exact_matches / denom if total else 0.0,
        precision=sum(r.precision for r in rows) / denom if total else 0.0,
        recall=sum(r.recall for r in rows) / denom if total else 0.0,
        f1=sum(r.f1 for r in rows) / denom if total else 0.0,
        hallucinated_count=hallucinated_count,
        hallucinated_items=hallucinated_items,
    )


def score_eval_predictions(
    dataset: EvalDataset | Sequence[EvalItem],
    predictions: Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> EvalScoreReport:
    """Score predicted answers against an offline COBOL comprehension dataset."""
    items = dataset.items if isinstance(dataset, EvalDataset) else list(dataset)
    pred_map = _normalize_predictions_payload(predictions)

    expected_ids = {item.id for item in items}
    unknown_ids = sorted(pid for pid in pred_map if pid not in expected_ids)

    scored = [_score_one_item(item, pred_map) for item in items]
    grouped: dict[str, list[ItemScoreDiff]] = {}
    for row in scored:
        grouped.setdefault(row.category, []).append(row)

    ordered_cats = [c for c in EVAL_CATEGORIES if c in grouped] + sorted(
        c for c in grouped if c not in EVAL_CATEGORIES
    )
    by_category = [_aggregate_category(cat, grouped[cat]) for cat in ordered_cats]

    total = len(scored)
    answered = sum(1 for r in scored if r.answered)
    exact = sum(1 for r in scored if r.exact_match)
    hallucinated_entries = sum(len(r.hallucinated) for r in scored) + len(unknown_ids)
    hallucinated_items = sum(1 for r in scored if r.hallucinated)

    cat_count = len(by_category)
    return EvalScoreReport(
        total_items=total,
        answered_count=answered,
        unanswered_count=total - answered,
        exact_match_count=exact,
        exact_match_rate=(exact / total) if total else 0.0,
        micro_precision=(sum(r.precision for r in scored) / total) if total else 0.0,
        micro_recall=(sum(r.recall for r in scored) / total) if total else 0.0,
        micro_f1=(sum(r.f1 for r in scored) / total) if total else 0.0,
        macro_exact_match=(
            sum(c.exact_match_rate for c in by_category) / cat_count
            if cat_count
            else 0.0
        ),
        macro_precision=(
            sum(c.precision for c in by_category) / cat_count if cat_count else 0.0
        ),
        macro_recall=(
            sum(c.recall for c in by_category) / cat_count if cat_count else 0.0
        ),
        macro_f1=(sum(c.f1 for c in by_category) / cat_count if cat_count else 0.0),
        hallucinated_count=hallucinated_entries,
        hallucinated_items=hallucinated_items,
        unknown_prediction_ids=unknown_ids,
        by_category=by_category,
        items=scored,
    )
