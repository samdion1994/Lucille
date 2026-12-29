"""Closed-loop, self-verifying mutation-killing COBOL ``.cut`` test synthesizer.

Implements the core pipeline behind ``lu mock improve <suite.cut>``:

1. Parse the existing ``.cut`` suite, fail-fast on unsafe symlink write targets,
   and run baseline mutation analysis via :mod:`lucille.mock.mutation.runner`
   (through an injectable :class:`MutationJudge` seam so unit tests stay fast
   and toolchain-free).
2. Refuse cleanly when the baseline suite is invalid, fails on the unmutated
   program (including partially failing suites), or produces an incomplete
   mutation report.
3. Short-circuit with zero AI CLI calls when no surviving mutants exist.
4. Resolve the configured local AI CLI (:mod:`lucille.core.ai`) and prompt it
   in budget-bounded batches with compact, grounded COBOL + ``.cut`` context
   and a strict JSON schema.
5. Verify every proposed test case against GnuCOBOL (zero trust in the LLM):
   - reject malformed ``.cut`` syntax, duplicate case names, forbidden
     suite-level/host-I/O directives, and dangerous verbatim COBOL verbs
     (``CALL``, ``EXEC``, file I/O, control-flow smuggling) via both pre-parse
     and post-parse AST checks;
   - skip redundant candidates when an earlier kept case already killed the
     target mutant collaterally;
   - append the candidate to an isolated temporary copy of the cumulative suite
     and run it against the **unmutated** program — reject any failure;
   - append the candidate to the **original baseline suite** and run it against
     the **target surviving mutant** — keep ONLY cases that independently kill
     (or time out) the target mutant.
6. Atomically write the updated suite (or preview under ``--dry-run``) after
   verifying full ancestor-chain symlink safety.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import tempfile
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from lucille.core import atomic_write
from lucille.core.ai import (
    AIConfig,
    StructuredRequest,
    prompt_budget,
    resolve_cli,
    run_structured,
)
from lucille.core.exit_codes import USAGE
from lucille.core.lines import split_source_lines
from lucille.core.paths import is_within_directory
from lucille.mock._lines import read_utf8_source, strip_inline_comment
from lucille.mock.dsl.parser import CutParseError, parse_cut
from lucille.mock.model import MockTestSuite
from lucille.mock.mutation._improve_safety import (
    check_case_ast_safety as _check_case_ast_safety,
)
from lucille.mock.mutation._improve_safety import (
    check_cut_block_preparse,
    sanitize_candidate_text,
)
from lucille.mock.mutation._improve_safety import (
    check_mock_directive_safety as _check_mock_directive_safety,
)
from lucille.mock.mutation._improve_safety import (
    strip_literals_and_comments as _strip_literals_and_comments,
)
from lucille.mock.mutation.operators import Mutant
from lucille.mock.mutation.report import MutantResult, MutationOutcome
from lucille.mock.mutation.runner import (
    SuiteRun,
    _run_one_mutant,
    _run_suite_once,
    run_mutation,
)

logger = logging.getLogger(__name__)

#: Known mutation operator names emitted by :mod:`lucille.mock.mutation.operators`.
KNOWN_OPERATORS: tuple[str, ...] = (
    "rel-swap",
    "arith-verb-swap",
    "move-literal",
    "boundary-literal",
    "stmt-delete",
)

#: Reserve space for instructions + JSON schema when targeting Copilot argv budget.
_COPILOT_OVERHEAD_CHARS = 3_000
#: Lines of COBOL context included above and below each surviving mutant.
_MUTANT_CONTEXT_RADIUS = 6
#: Maximum lines of DATA DIVISION included in a grounded prompt.
_MAX_DATA_LINES = 80
#: Maximum characters of the existing ``.cut`` suite included as style context.
_MAX_CUT_EXCERPT_CHARS = 3_500
#: Minimum upper bound on AI proposals evaluated per batch (DoS protection).
_MIN_BATCH_PROPOSAL_CAP = 20

RejectionStage = Literal[
    "unknown_mutant",
    "syntax",
    "duplicate_name",
    "baseline_failed",
    "did_not_kill",
]

IMPROVE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "cases": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "mutant_id": {"type": "string"},
                    "name": {"type": "string"},
                    "reason": {"type": "string"},
                    "cut_block": {"type": "string"},
                },
                "required": ["mutant_id", "name", "reason", "cut_block"],
            },
        }
    },
    "required": ["cases"],
}

_IMPROVE_INSTRUCTIONS = (
    "You synthesize minimal, deterministic COBOL unit test cases in Lucille's "
    ".cut DSL to kill surviving mutations. Reply ONLY with JSON matching the "
    "schema.\n"
    "Lucille .cut TESTCASE syntax (strict rules):\n"
    '- Start with: TESTCASE "<unique descriptive name>"\n'
    "- There is NO END-TEST keyword; a TESTCASE runs until the next TESTCASE.\n"
    "- Optional mocks: MOCK <CATEGORY> <KEY> ... END-MOCK (copy mock patterns "
    "from the existing suite so all reachable boundaries stay mocked).\n"
    "- Setup moves before PERFORM: MOVE <value> TO <data-name> (NO trailing "
    "period).\n"
    "- Invoke target paragraph: PERFORM <PARAGRAPH-NAME> (NO trailing period).\n"
    "- Assertions after PERFORM: EXPECT <data-name> [NOT] TO BE "
    "[GREATER THAN | LESS THAN | GREATER THAN OR EQUAL TO | LESS THAN OR "
    "EQUAL TO] <value> (NO trailing period).\n"
    "- Optional call checks: VERIFY <CATEGORY> <KEY> WAS CALLED ONCE.\n"
    "- NEVER emit TESTSUITE, PROGRAM, BEFORE-ALL, BEFORE-EACH, AFTER-EACH, "
    "AFTER-ALL, USE REAL, EXPECT FILE, SAVE FILE, or FROM CSV.\n"
    "- Each entry in 'cases' must contain exactly ONE TESTCASE block targeting "
    "one listed mutant_id, with a unique name not already in the suite, whose "
    "EXPECT assertions pass on the ORIGINAL program and FAIL on the MUTATED "
    "program."
)

# Re-export safety helpers used by tests/callers.
__safety_exports__ = (
    _check_case_ast_safety,
    _check_mock_directive_safety,
    _strip_literals_and_comments,
)


def _max_proposals_per_batch(batch_size: int) -> int:
    """Cap proposals evaluated per AI batch to bound GnuCOBOL compile/run work."""
    return max(batch_size * 2, _MIN_BATCH_PROPOSAL_CAP)


# Lightweight PROCEDURE DIVISION paragraph/section header recognition (fixed format).
_PROC_DIV_RE = re.compile(r"\bPROCEDURE\s+DIVISION\b", re.IGNORECASE)
_DATA_DIV_RE = re.compile(r"\bDATA\s+DIVISION\b", re.IGNORECASE)
_PARA_HEADER_RE = re.compile(
    r"^([A-Z0-9][A-Z0-9-]*)(?:\s+(SECTION)(?:\s+\d+)?)?\s*\.\s*$", re.IGNORECASE
)
_NON_PARAGRAPH_HEADERS: frozenset[str] = frozenset(
    {
        "ELSE",
        "CONTINUE",
        "EXIT",
        "GOBACK",
        "STOP",
        "DECLARATIVES",
        "NEXT",
        "IF",
        "EVALUATE",
        "PERFORM",
        "MOVE",
        "ADD",
        "SUBTRACT",
        "MULTIPLY",
        "DIVIDE",
        "COMPUTE",
        "SET",
        "INITIALIZE",
        "RETURN",
        "RELEASE",
        "DISPLAY",
        "ACCEPT",
        "OPEN",
        "CLOSE",
        "READ",
        "WRITE",
        "REWRITE",
        "DELETE",
        "START",
        "CALL",
        "EXEC",
    }
)
_COBOL_IDENT_RE = re.compile(r"\b[A-Z][A-Z0-9-]{1,}\b", re.IGNORECASE)
_FENCE_RE = re.compile(r"^```[A-Za-z0-9_-]*\s*\n([\s\S]*?)\n```\s*$")


class ImproveError(Exception):
    """Unrecoverable error preventing ``lu mock improve`` from completing."""

    def __init__(self, message: str, *, exit_code: int = 1) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code


@dataclass(frozen=True)
class ImproveOptions:
    """Execution options for :func:`improve_suite`."""

    copybook_paths: tuple[str, ...] = ()
    timeout_seconds: int = 15
    jobs: int = 1
    coverage_gate: bool = True
    mainframe_signs: bool = False
    toolchain: str | None = None
    max_mutants: int | None = None
    max_cases: int = 5
    max_rounds: int = 1
    batch_size: int = 5
    operators: tuple[str, ...] = ()
    paragraphs: tuple[str, ...] = ()
    out_path: Path | None = None
    dry_run: bool = False


@dataclass(frozen=True)
class TargetedMutant:
    """One surviving mutant assigned a stable prompt ID (``M001``, ...)."""

    mutant_id: str
    mutant: Mutant
    paragraph: str = ""
    detail: str = ""
    hint: str = ""


@dataclass(frozen=True)
class CandidateProposal:
    """One candidate test case parsed from the AI CLI response."""

    mutant_id: str
    name: str
    reason: str
    cut_block: str


@dataclass(frozen=True)
class RejectedCandidate:
    """One proposed test case rejected by a verification gate."""

    mutant_id: str
    name: str
    stage: RejectionStage
    detail: str


@dataclass(frozen=True)
class KeptCase:
    """One verified test case that passed baseline and killed its target mutant."""

    name: str
    reason: str
    cut_block: str
    killed_mutant_ids: tuple[str, ...]


@dataclass
class ImproveReport:
    """Structured summary of one ``lu mock improve`` run."""

    program: str
    cut: str
    output_path: str | None
    dry_run: bool
    engine: str | None = None
    model: str | None = None
    baseline_score: float | None = None
    updated_score: float | None = None
    baseline_killed: int = 0
    baseline_survived: int = 0
    baseline_scored: int = 0
    targeted_mutants: int = 0
    rounds_run: int = 0
    batches_run: int = 0
    candidates_proposed: int = 0
    kept: list[KeptCase] = field(default_factory=list)
    collateral_killed: list[str] = field(default_factory=list)
    rejected: list[RejectedCandidate] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    wrote_suite: bool = False
    updated_cut_text: str | None = None

    def rejection_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for item in self.rejected:
            counts[item.stage] = counts.get(item.stage, 0) + 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "program": self.program,
            "cut": self.cut,
            "output_path": self.output_path,
            "dry_run": self.dry_run,
            "wrote_suite": self.wrote_suite,
            "engine": self.engine,
            "model": self.model,
            "baseline_score": self.baseline_score,
            "updated_score": self.updated_score,
            "baseline": {
                "killed": self.baseline_killed,
                "survived": self.baseline_survived,
                "scored": self.baseline_scored,
            },
            "targeted_mutants": self.targeted_mutants,
            "rounds_run": self.rounds_run,
            "batches_run": self.batches_run,
            "candidates_proposed": self.candidates_proposed,
            "kept": [
                {
                    "name": c.name,
                    "reason": c.reason,
                    "killed_mutant_ids": list(c.killed_mutant_ids),
                    "cut_block": c.cut_block,
                }
                for c in self.kept
            ],
            "collateral_killed": list(self.collateral_killed),
            "rejected": [
                {
                    "mutant_id": r.mutant_id,
                    "name": r.name,
                    "stage": r.stage,
                    "detail": r.detail,
                }
                for r in self.rejected
            ],
            "rejection_counts": self.rejection_counts(),
            "notes": list(self.notes),
        }


class MutationJudge(Protocol):
    """Ground-truth execution seam (default backed by GnuCOBOL via mutation.runner)."""

    def run_mutation_analysis(
        self,
        source_path: Path,
        cut_path: Path,
        options: ImproveOptions,
        mutant_filter: Callable[[list[Mutant]], list[Mutant]] | None,
    ) -> tuple[list[str], MutationOutcome | None, list[str]]: ...

    def run_baseline_check(
        self,
        source_text: str,
        source_path: Path,
        candidate_cut_path: Path,
        options: ImproveOptions,
        *,
        cut_origin: Path | None = None,
    ) -> SuiteRun: ...

    def run_mutant_check(
        self,
        mutant: Mutant,
        original_lines: list[str],
        source_path: Path,
        candidate_cut_path: Path,
        options: ImproveOptions,
        *,
        cut_origin: Path | None = None,
    ) -> tuple[MutantResult, list[str]]: ...


class DefaultMutationJudge:
    """Real ground-truth judge backed by :mod:`lucille.mock.mutation.runner`."""

    def run_mutation_analysis(
        self,
        source_path: Path,
        cut_path: Path,
        options: ImproveOptions,
        mutant_filter: Callable[[list[Mutant]], list[Mutant]] | None,
    ) -> tuple[list[str], MutationOutcome | None, list[str]]:
        copybooks = list(options.copybook_paths) or None
        return run_mutation(
            source_path,
            cut_path,
            copybooks,
            timeout_seconds=options.timeout_seconds,
            jobs=options.jobs,
            coverage_gate=options.coverage_gate,
            mainframe_signs=options.mainframe_signs,
            mutant_filter=mutant_filter,
        )

    def run_baseline_check(
        self,
        source_text: str,
        source_path: Path,
        candidate_cut_path: Path,
        options: ImproveOptions,
        *,
        cut_origin: Path | None = None,
    ) -> SuiteRun:
        copybooks = list(options.copybook_paths) or None
        return _run_suite_once(
            source_text,
            source_path.name,
            candidate_cut_path,
            copybooks,
            options.timeout_seconds,
            source_origin=source_path,
            cut_origin=cut_origin,
            mainframe_signs=options.mainframe_signs,
        )

    def run_mutant_check(
        self,
        mutant: Mutant,
        original_lines: list[str],
        source_path: Path,
        candidate_cut_path: Path,
        options: ImproveOptions,
        *,
        cut_origin: Path | None = None,
    ) -> tuple[MutantResult, list[str]]:
        copybooks = list(options.copybook_paths) or None
        return _run_one_mutant(
            mutant,
            original_lines,
            source_path.name,
            candidate_cut_path,
            copybooks,
            options.timeout_seconds,
            source_origin=source_path,
            cut_origin=cut_origin,
            mainframe_signs=options.mainframe_signs,
        )


@contextlib.contextmanager
def _toolchain_override(toolchain: str | None) -> Iterator[None]:
    """Temporarily override ``LUCILLE_MOCK_TOOLCHAIN`` for the duration of a run."""
    if toolchain is None:
        yield
        return
    key = "LUCILLE_MOCK_TOOLCHAIN"
    previous = os.environ.get(key)
    os.environ[key] = toolchain
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = previous


# -- Source context & mutant filtering ----------------------------------------


def _is_cobol_comment(code: str, *, fixed: bool = True) -> bool:
    if fixed and len(code) >= 7 and code[6] in ("*", "/", "D", "d"):
        return True
    return code.lstrip().startswith("*>")


def _source_code_area(raw: str, *, fixed: bool) -> str | None:
    """Return the code area of *raw* (without inline ``*>`` comments), or None if comment."""
    code = raw[:72] if fixed else raw
    if _is_cobol_comment(code, fixed=fixed):
        return None
    area = code[7:] if (fixed and len(code) > 7) else code
    return strip_inline_comment(area, rstrip=True)


def _parse_procedure_header(stripped: str) -> tuple[str, bool] | None:
    """Return ``(name, is_section)`` for a paragraph/section header, or None."""
    match = _PARA_HEADER_RE.match(stripped)
    if match is None:
        return None
    name = match.group(1).upper()
    if name.startswith("END-") or name in _NON_PARAGRAPH_HEADERS:
        return None
    return name, match.group(2) is not None


def _line_scopes(paragraph: str, section: str) -> tuple[str, ...]:
    """Return active ``(paragraph?, section?)`` scope names, innermost first."""
    if paragraph and section:
        return (paragraph, section)
    if paragraph:
        return (paragraph,)
    return (section,) if section else ()


def _procedure_scopes_by_line(lines: Sequence[str]) -> dict[int, tuple[str, ...]]:
    """Map 1-based PROCEDURE DIVISION line numbers to active ``(paragraph?, section?)``."""
    from lucille.cobol.api import detect_fixed_format

    fixed = detect_fixed_format("\n".join(lines))
    mapping: dict[int, tuple[str, ...]] = {}
    in_proc = False
    section = ""
    paragraph = ""
    for line_no, raw in enumerate(lines, start=1):
        area = _source_code_area(raw, fixed=fixed)
        stripped = area.strip() if area else ""
        if not stripped:
            continue
        if not in_proc:
            in_proc = _PROC_DIV_RE.search(area or "") is not None
            continue
        indent = len(area or "") - len((area or "").lstrip())
        hdr = _parse_procedure_header(stripped) if (not fixed or indent < 4) else None
        if hdr is not None:
            section, paragraph = (hdr[0], "") if hdr[1] else (section, hdr[0])
        if scopes := _line_scopes(paragraph, section):
            mapping[line_no] = scopes
    return mapping


def _paragraph_by_line(lines: Sequence[str]) -> dict[int, str]:
    """Map 1-based PROCEDURE DIVISION line numbers to innermost paragraph/section."""
    return {
        line_no: scopes[0]
        for line_no, scopes in _procedure_scopes_by_line(lines).items()
    }


def build_mutant_filter(
    original_lines: Sequence[str], options: ImproveOptions
) -> Callable[[list[Mutant]], list[Mutant]] | None:
    """Return a mutant filter for ``--operators``, ``--paragraphs``, ``--max-mutants``."""
    op_set = {op.strip().lower() for op in options.operators if op.strip()}
    para_set = {p.strip().upper() for p in options.paragraphs if p.strip()}
    limit = options.max_mutants
    if not op_set and not para_set and limit is None:
        return None
    scope_map = _procedure_scopes_by_line(original_lines) if para_set else {}

    def _filter(mutants: list[Mutant]) -> list[Mutant]:
        selected = mutants
        if op_set:
            selected = [m for m in selected if m.operator.lower() in op_set]
        if para_set:
            selected = [
                m
                for m in selected
                if any(name in para_set for name in scope_map.get(m.line, ()))
            ]
        if limit is not None:
            selected = selected[:limit]
        return selected

    return _filter


def _extract_data_division_lines(
    lines: Sequence[str], targets: Sequence[TargetedMutant]
) -> list[str]:
    """Extract compact DATA DIVISION declarations, prioritizing referenced names."""
    from lucille.cobol.api import detect_fixed_format

    fixed = detect_fixed_format("\n".join(lines))
    in_data = False
    data_lines: list[tuple[int, str]] = []
    for line_no, raw in enumerate(lines, start=1):
        code = raw[:72] if fixed else raw
        if _is_cobol_comment(code, fixed=fixed) or not code.strip():
            continue
        if _PROC_DIV_RE.search(strip_inline_comment(code, rstrip=True)):
            break
        if not in_data:
            if _DATA_DIV_RE.search(strip_inline_comment(code, rstrip=True)):
                in_data = True
            continue
        data_lines.append((line_no, code.rstrip()))
    if len(data_lines) <= _MAX_DATA_LINES:
        return [f"{n}: {text}" for n, text in data_lines]
    referenced = {
        tok.upper()
        for t in targets
        for tok in _COBOL_IDENT_RE.findall(t.mutant.original)
    }
    prioritized = [
        (n, text)
        for n, text in data_lines
        if any(tok.upper() in referenced for tok in _COBOL_IDENT_RE.findall(text))
    ]
    chosen = prioritized[:_MAX_DATA_LINES] or data_lines[:_MAX_DATA_LINES]
    return [f"{n}: {text}" for n, text in chosen]


def _extract_source_windows(
    lines: Sequence[str], targets: Sequence[TargetedMutant]
) -> str:
    """Build merged numbered source excerpts around each targeted mutant."""
    total = len(lines)
    ranges = sorted(
        (
            max(1, t.mutant.line - _MUTANT_CONTEXT_RADIUS),
            min(total, t.mutant.line + _MUTANT_CONTEXT_RADIUS),
        )
        for t in targets
    )
    merged: list[tuple[int, int]] = []
    for start, end in ranges:
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    blocks: list[str] = []
    for start, end in merged:
        snippet = [f"{ln:4d}: {lines[ln - 1].rstrip()}" for ln in range(start, end + 1)]
        blocks.append("\n".join(snippet))
    return "\n...\n".join(blocks)


def _format_mutant_entries(
    targets: Sequence[TargetedMutant],
    prior_feedback: dict[str, list[str]],
) -> str:
    """Format surviving mutant descriptions and any prior rejection hints."""
    parts: list[str] = []
    for target in targets:
        m = target.mutant
        loc = f"line {m.line}"
        if target.paragraph:
            loc += f" (paragraph {target.paragraph})"
        entry = [
            f"- {target.mutant_id}: {loc} [{m.operator}] {m.description}",
            f"  original: {m.original.strip()}",
            f"  mutated:  {m.mutated.strip()}",
        ]
        if target.hint:
            entry.append(f"  hint: {target.hint}")
        elif target.detail:
            entry.append(f"  note: {target.detail}")
        for note in prior_feedback.get(target.mutant_id, ())[-2:]:
            entry.append(f"  prior attempt failed: {note}")
        parts.append("\n".join(entry))
    return "\n".join(parts)


def _trim_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= 20:
        return text[: max(0, limit)]
    return text[: limit - 16] + "\n*> ... truncated"


def _build_prompt(
    program_name: str,
    original_lines: Sequence[str],
    cut_text: str,
    existing_names: Sequence[str],
    targets: Sequence[TargetedMutant],
    prior_feedback: dict[str, list[str]],
    budget: int,
    *,
    truncate: bool = True,
) -> str:
    """Construct a compact, grounded prompt (trimmed to *budget* when *truncate*)."""
    mutants_section = _format_mutant_entries(targets, prior_feedback)
    windows = _extract_source_windows(original_lines, targets)
    data_text = "\n".join(_extract_data_division_lines(original_lines, targets))
    names_text = ", ".join(f'"{name}"' for name in existing_names)
    cut_excerpt = _trim_text(cut_text.strip(), _MAX_CUT_EXCERPT_CHARS)

    def _assemble(data_part: str, cut_part: str, win_part: str) -> str:
        sections = [
            f"Program: {program_name}",
            f"Existing TESTCASE names (DO NOT reuse): {names_text or '(none)'}",
            "Surviving mutants to kill (propose one TESTCASE per mutant_id):\n"
            + mutants_section,
            "Relevant COBOL PROCEDURE context:\n" + win_part,
        ]
        if data_part:
            sections.append("Relevant DATA DIVISION items:\n" + data_part)
        if cut_part:
            sections.append(
                "Existing .cut suite (follow its conventions):\n" + cut_part
            )
        return "\n\n".join(sections)

    prompt = _assemble(data_text, cut_excerpt, windows)
    if not truncate or len(prompt) <= budget:
        return prompt
    prompt = _assemble(
        _trim_text(data_text, 1_500), _trim_text(cut_excerpt, 1_500), windows
    )
    if len(prompt) <= budget:
        return prompt
    prompt = _assemble(
        "",
        _trim_text(cut_excerpt, 800),
        _trim_text(windows, max(500, budget // 2)),
    )
    return prompt[:budget]


def _plan_batches(
    targets: Sequence[TargetedMutant],
    batch_size: int,
    budget: int,
    estimate_fn: Callable[[Sequence[TargetedMutant]], int],
) -> list[list[TargetedMutant]]:
    """Group *targets* into batches bounded by *batch_size* and prompt *budget*."""
    batches: list[list[TargetedMutant]] = []
    current: list[TargetedMutant] = []
    for target in targets:
        candidate = [*current, target]
        fits = len(candidate) <= batch_size and (
            not current or estimate_fn(candidate) <= budget
        )
        if fits:
            current = candidate
        else:
            if current:
                batches.append(current)
            current = [target]
    if current:
        batches.append(current)
    return batches


# -- Candidate parsing & defense-in-depth safety validation -------------------


def _clean_cut_block(raw: str) -> str:
    """Strip accidental markdown code fences and normalize line endings."""
    text = raw.strip()
    fence = _FENCE_RE.match(text)
    if fence:
        text = fence.group(1).strip()
    return "\n".join(split_source_lines(text)).strip()


def _parse_proposals(data: dict[str, Any]) -> list[CandidateProposal]:
    """Extract typed candidate proposals from the AI CLI JSON object."""
    raw_cases = data.get("cases")
    if not isinstance(raw_cases, list):
        return []
    proposals: list[CandidateProposal] = []
    for entry in raw_cases:
        if not isinstance(entry, dict):
            continue
        mutant_id = sanitize_candidate_text(str(entry.get("mutant_id") or ""))
        name = sanitize_candidate_text(str(entry.get("name") or ""))
        reason = sanitize_candidate_text(str(entry.get("reason") or ""))
        cut_block = _clean_cut_block(str(entry.get("cut_block") or ""))
        proposals.append(
            CandidateProposal(
                mutant_id=mutant_id,
                name=name,
                reason=reason,
                cut_block=cut_block,
            )
        )
    return proposals


def _append_cut_block(base_cut_text: str, cut_block: str, newline: str = "\n") -> str:
    """Append *cut_block* cleanly onto *base_cut_text* using *newline* endings."""
    base = base_cut_text.rstrip("\r\n")
    block_lines = split_source_lines(cut_block)
    block = newline.join(block_lines)
    return f"{base}{newline}{newline}{block}{newline}"


def _validate_candidate_syntax(
    proposal: CandidateProposal,
    current_cut_text: str,
    existing_names: set[str],
    expected_case_count: int,
    baseline_profiles: tuple[str, ...] = (),
    current_suite: MockTestSuite | None = None,
) -> tuple[str | None, MockTestSuite | None, RejectedCandidate | None]:
    """Validate candidate DSL syntax, AST/COBOL safety, case count, and uniqueness.

    Returns ``(parsed_case_name, parsed_suite, None)`` on success or
    ``(None, None, RejectedCandidate)``.
    """
    if (pre_err := check_cut_block_preparse(proposal.cut_block)) is not None:
        return (
            None,
            None,
            RejectedCandidate(proposal.mutant_id, proposal.name, "syntax", pre_err),
        )
    combined = _append_cut_block(current_cut_text, proposal.cut_block)
    try:
        suite = parse_cut(combined)
    except CutParseError as exc:
        return (
            None,
            None,
            RejectedCandidate(proposal.mutant_id, proposal.name, "syntax", str(exc)),
        )
    if len(suite.test_cases) != expected_case_count + 1:
        added = len(suite.test_cases) - expected_case_count
        return (
            None,
            None,
            RejectedCandidate(
                proposal.mutant_id,
                proposal.name,
                "syntax",
                f"candidate must add exactly 1 TESTCASE (got {added})",
            ),
        )
    new_case = suite.test_cases[-1]
    safe_name = sanitize_candidate_text(new_case.name)
    if (
        ast_err := _check_case_ast_safety(
            suite,
            new_case,
            baseline_profiles,
            baseline_suite=current_suite,
        )
    ) is not None:
        return (
            None,
            None,
            RejectedCandidate(proposal.mutant_id, safe_name, "syntax", ast_err),
        )
    if new_case.name in existing_names:
        return (
            None,
            None,
            RejectedCandidate(
                proposal.mutant_id,
                safe_name,
                "duplicate_name",
                f"TESTCASE {safe_name!r} already exists in suite",
            ),
        )
    return new_case.name, suite, None


def _run_mutant_check_with_text(
    mutant: Mutant,
    cut_text: str,
    original_lines: list[str],
    source_path: Path,
    cut_origin: Path,
    options: ImproveOptions,
    judge: MutationJudge,
) -> MutantResult:
    """Run one mutant check against *cut_text* stored in an isolated temp dir."""
    with tempfile.TemporaryDirectory(prefix="lucille-improve-") as tmp_dir:
        temp_cut = Path(tmp_dir) / "candidate.cut"
        temp_cut.write_text(cut_text, encoding="utf-8", newline="\n")
        mutant_result, _notes = judge.run_mutant_check(
            mutant,
            original_lines,
            source_path,
            temp_cut,
            options,
            cut_origin=cut_origin,
        )
    return mutant_result


def _verify_candidate_execution(
    proposal: CandidateProposal,
    case_name: str,
    target: TargetedMutant,
    cumulative_cut_text: str,
    isolated_cut_text: str,
    source_text: str,
    original_lines: list[str],
    source_path: Path,
    cut_origin: Path,
    options: ImproveOptions,
    judge: MutationJudge,
) -> RejectedCandidate | None:
    """Verify candidate passes baseline (cumulative) and independently kills *target*."""
    with tempfile.TemporaryDirectory(prefix="lucille-improve-") as tmp_dir:
        candidate_cut_path = Path(tmp_dir) / "candidate.cut"
        candidate_cut_path.write_text(
            cumulative_cut_text, encoding="utf-8", newline="\n"
        )
        baseline_run = judge.run_baseline_check(
            source_text,
            source_path,
            candidate_cut_path,
            options,
            cut_origin=cut_origin,
        )
        if baseline_run.status != "passed":
            detail = (
                f"{baseline_run.status}: {baseline_run.detail}"
                if baseline_run.detail
                else baseline_run.status
            )
            return RejectedCandidate(
                proposal.mutant_id, case_name, "baseline_failed", detail
            )
        # Prove THIS candidate independently kills target.mutant on top of the
        # original baseline suite (never riding on an earlier kept case).
        isolated_cut_path = Path(tmp_dir) / "isolated.cut"
        isolated_cut_path.write_text(isolated_cut_text, encoding="utf-8", newline="\n")
        mutant_result, _notes = judge.run_mutant_check(
            target.mutant,
            original_lines,
            source_path,
            isolated_cut_path,
            options,
            cut_origin=cut_origin,
        )
        if mutant_result.status not in ("killed", "timeout"):
            detail = f"mutant {target.mutant_id} stayed {mutant_result.status}"
            if mutant_result.detail:
                detail += f" ({mutant_result.detail})"
            return RejectedCandidate(
                proposal.mutant_id, case_name, "did_not_kill", detail
            )
    return None


# -- Symlink-safe atomic output -----------------------------------------------


def _os_ancestor_symlinks() -> frozenset[Path]:
    """OS-level root/temp symlinks (e.g. macOS ``/tmp``, ``/var``, ``/etc``)."""
    prefixes: set[Path] = set()
    for base in (Path("/tmp"), Path("/var"), Path("/etc"), Path(tempfile.gettempdir())):
        if not base.is_absolute():
            continue
        cur = Path(base.anchor)
        for part in base.parts[1:]:
            cur = cur / part
            if cur.is_symlink():
                prefixes.add(cur)
    return frozenset(prefixes)


def _walk_uncollapsed(
    base: Path,
    parts: Sequence[str],
    *,
    label: str,
    skip_symlinks: frozenset[Path] = frozenset(),
) -> Path:
    """Walk raw uncollapsed *parts* from *base*, refusing symlinks before ``..``."""
    cur = base
    last = len(parts) - 1
    for idx, part in enumerate(parts):
        if part in ("", "."):
            continue
        if part == "..":
            cur = cur.parent
            continue
        cur = cur / part
        if cur.is_symlink():
            if idx < last and cur in skip_symlinks:
                cur = cur.resolve()
                continue
            raise ImproveError(f"refusing to follow symlink in {label}: {cur}")
    if cur.is_symlink():
        raise ImproveError(f"refusing to follow symlink in {label}: {cur}")
    return cur


def _check_safe_write_path(
    target: Path, anchor: Path, *, require_within_anchor: bool = False
) -> None:
    """Refuse symlinks along raw uncollapsed path segments or anchor escapes."""
    if target.is_symlink():
        raise ImproveError(f"refusing to write through symlink: {target}")
    if target.is_absolute():
        _walk_uncollapsed(
            Path(target.anchor),
            target.parts[1:],
            label=f"output path {target}",
            skip_symlinks=_os_ancestor_symlinks(),
        )
    else:
        resolved_cwd = Path.cwd().resolve()
        _walk_uncollapsed(resolved_cwd, target.parts, label=f"output path {target}")
        abs_cwd = Path(os.path.abspath(Path.cwd()))
        abs_target = Path(os.path.abspath(target))
        if abs_target.is_relative_to(abs_cwd) and not is_within_directory(
            abs_target, abs_cwd
        ):
            raise ImproveError(f"output path escapes {abs_cwd}: {target}")
    if require_within_anchor and not is_within_directory(target, anchor):
        raise ImproveError(f"output path escapes {anchor}: {target}")


def _check_not_source_path(dest: Path, source_path: Path) -> None:
    """Refuse writing the updated ``.cut`` suite over the COBOL program under test."""
    if dest.resolve() == source_path.resolve() or (
        dest.exists() and source_path.exists() and dest.samefile(source_path)
    ):
        raise ImproveError(
            f"refusing to overwrite COBOL source file with .cut suite: {dest}",
            exit_code=USAGE,
        )


def _write_updated_suite(
    dest: Path,
    anchor: Path,
    updated_text: str,
    *,
    source_path: Path,
    require_within_anchor: bool = False,
) -> None:
    """Validate *dest* against source overwrite & symlink escapes, then write atomically."""
    _check_not_source_path(dest, source_path)
    _check_safe_write_path(dest, anchor, require_within_anchor=require_within_anchor)
    dest.parent.mkdir(parents=True, exist_ok=True)
    _check_not_source_path(dest, source_path)
    _check_safe_write_path(dest, anchor, require_within_anchor=require_within_anchor)
    atomic_write.write_text(dest, updated_text, encoding="utf-8", newline="")


# -- Baseline validation & closed-loop driver ---------------------------------


def _validate_baseline_outcome(
    problems: list[str], outcome: MutationOutcome | None
) -> MutationOutcome:
    """Refuse cleanly if baseline mutation analysis failed or was incomplete."""
    if problems:
        raise ImproveError("; ".join(problems))
    if outcome is None:
        raise ImproveError("mutation analysis returned no outcome")
    if outcome.excluded_cases:
        names = ", ".join(repr(n) for n in outcome.excluded_cases)
        raise ImproveError(
            f"baseline suite has {len(outcome.excluded_cases)} failing case(s) "
            f"on the unmutated program ({names}); fix the baseline suite before "
            "running improve"
        )
    if not outcome.complete:
        raise ImproveError(
            f"mutation analysis was incomplete ({outcome.errors} toolchain error(s)); "
            "re-run once the toolchain is healthy"
        )
    return outcome


def _build_targeted_mutants(
    outcome: MutationOutcome, original_lines: Sequence[str]
) -> list[TargetedMutant]:
    """Assign stable IDs (``M001``, ...) to every surviving mutant."""
    para_map = _paragraph_by_line(original_lines)
    survivors = [r for r in outcome.results if r.status == "survived"]
    return [
        TargetedMutant(
            mutant_id=f"M{idx:03d}",
            mutant=res.mutant,
            paragraph=para_map.get(res.mutant.line, ""),
            detail=res.detail,
            hint=res.hint,
        )
        for idx, res in enumerate(survivors, start=1)
    ]


@dataclass
class _LoopState:
    source_path: Path
    cut_path: Path
    source_text: str
    original_lines: list[str]
    baseline_cut_text: str
    baseline_profiles: tuple[str, ...]
    current_cut_text: str
    current_suite: MockTestSuite
    newline: str
    existing_names: set[str]
    case_count: int
    remaining: dict[str, TargetedMutant]
    prior_feedback: dict[str, list[str]]
    options: ImproveOptions
    judge: MutationJudge
    report: ImproveReport


def _already_killed_collaterally(state: _LoopState, target: TargetedMutant) -> bool:
    """Return True when earlier kept cases in this run already kill *target*."""
    if not state.report.kept:
        return False
    res = _run_mutant_check_with_text(
        target.mutant,
        state.current_cut_text,
        state.original_lines,
        state.source_path,
        state.cut_path,
        state.options,
        state.judge,
    )
    return res.status in ("killed", "timeout")


def _evaluate_proposal(state: _LoopState, proposal: CandidateProposal) -> None:
    """Run all self-verification gates on one LLM proposal and update *state*."""
    state.report.candidates_proposed += 1
    target = state.remaining.get(proposal.mutant_id)
    if target is None:
        state.report.rejected.append(
            RejectedCandidate(
                proposal.mutant_id,
                proposal.name,
                "unknown_mutant",
                f"mutant_id {proposal.mutant_id!r} is not an active surviving mutant",
            )
        )
        return
    if _already_killed_collaterally(state, target):
        state.remaining.pop(proposal.mutant_id, None)
        state.report.collateral_killed.append(proposal.mutant_id)
        state.report.notes.append(
            f"mutant {proposal.mutant_id} was already killed collaterally by "
            f"earlier kept case(s); skipped redundant candidate {proposal.name!r}"
        )
        return
    case_name, parsed_suite, syntax_err = _validate_candidate_syntax(
        proposal,
        state.current_cut_text,
        state.existing_names,
        state.case_count,
        state.baseline_profiles,
        current_suite=state.current_suite,
    )
    if syntax_err is not None or case_name is None or parsed_suite is None:
        assert syntax_err is not None
        state.report.rejected.append(syntax_err)
        state.prior_feedback.setdefault(proposal.mutant_id, []).append(
            f"{syntax_err.stage}: {syntax_err.detail}"
        )
        return
    cumulative_cut_text = _append_cut_block(
        state.current_cut_text, proposal.cut_block, newline=state.newline
    )
    isolated_cut_text = _append_cut_block(
        state.baseline_cut_text, proposal.cut_block, newline=state.newline
    )
    exec_err = _verify_candidate_execution(
        proposal,
        case_name,
        target,
        cumulative_cut_text,
        isolated_cut_text,
        state.source_text,
        state.original_lines,
        state.source_path,
        state.cut_path,
        state.options,
        state.judge,
    )
    if exec_err is not None:
        state.report.rejected.append(exec_err)
        state.prior_feedback.setdefault(proposal.mutant_id, []).append(
            f"{exec_err.stage}: {exec_err.detail}"
        )
        return
    state.current_cut_text = cumulative_cut_text
    state.current_suite = parsed_suite
    state.existing_names.add(case_name)
    state.case_count += 1
    state.remaining.pop(proposal.mutant_id, None)
    state.report.kept.append(
        KeptCase(
            name=case_name,
            reason=proposal.reason,
            cut_block=proposal.cut_block,
            killed_mutant_ids=(proposal.mutant_id,),
        )
    )


def _run_one_batch(
    state: _LoopState,
    batch: Sequence[TargetedMutant],
    effective_budget: int,
    engine: str,
    command: list[str],
    ai_config: AIConfig,
) -> None:
    """Invoke the AI CLI for one batch in an isolated temp dir and verify proposals."""
    prompt = _build_prompt(
        state.source_path.name,
        state.original_lines,
        state.current_cut_text,
        sorted(state.existing_names),
        batch,
        state.prior_feedback,
        effective_budget,
    )
    request = StructuredRequest(
        prompt=prompt,
        instructions=_IMPROVE_INSTRUCTIONS,
        schema=IMPROVE_SCHEMA,
        allow_read=False,
    )
    with tempfile.TemporaryDirectory(prefix="lucille-ai-") as ai_cwd:
        result = run_structured(
            request,
            engine=engine,
            command=command,
            cwd=Path(ai_cwd),
            model=ai_config.model,
            timeout=ai_config.timeout,
            max_turns=ai_config.max_turns,
        )
    state.report.batches_run += 1
    proposals = _parse_proposals(result.data)
    cap = _max_proposals_per_batch(state.options.batch_size)
    if len(proposals) > cap:
        state.report.notes.append(
            f"capped AI batch output from {len(proposals)} to {cap} proposals"
        )
        proposals = proposals[:cap]
    for proposal in proposals:
        if len(state.report.kept) >= state.options.max_cases:
            break
        _evaluate_proposal(state, proposal)


def _run_synthesis_rounds(
    state: _LoopState,
    engine: str,
    command: list[str],
    ai_config: AIConfig,
) -> None:
    """Prompt the local AI CLI in budget-bounded batches and verify candidates."""
    raw_budget = prompt_budget(engine)
    effective_budget = (
        max(4_000, raw_budget - _COPILOT_OVERHEAD_CHARS)
        if engine == "copilot"
        else raw_budget
    )
    for _round in range(1, state.options.max_rounds + 1):
        if not state.remaining or len(state.report.kept) >= state.options.max_cases:
            break
        state.report.rounds_run += 1
        before_kept = len(state.report.kept)
        before_rejected = len(state.report.rejected)
        before_remaining = len(state.remaining)
        targets = list(state.remaining.values())

        def _estimate(batch: Sequence[TargetedMutant]) -> int:
            return len(
                _build_prompt(
                    state.source_path.name,
                    state.original_lines,
                    state.current_cut_text,
                    sorted(state.existing_names),
                    batch,
                    state.prior_feedback,
                    effective_budget,
                    truncate=False,
                )
            )

        batches = _plan_batches(
            targets, state.options.batch_size, effective_budget, _estimate
        )
        for batch in batches:
            if len(state.report.kept) >= state.options.max_cases:
                break
            _run_one_batch(state, batch, effective_budget, engine, command, ai_config)
        if (
            len(state.report.kept) == before_kept
            and len(state.report.rejected) == before_rejected
            and len(state.remaining) == before_remaining
        ):
            break


def _compute_updated_score(report: ImproveReport) -> float | None:
    if report.baseline_scored <= 0:
        return None
    newly_killed = len(
        {mid for case in report.kept for mid in case.killed_mutant_ids}
        | set(report.collateral_killed)
    )
    return (report.baseline_killed + newly_killed) / report.baseline_scored


def improve_suite(
    source_path: Path,
    cut_path: Path,
    *,
    ai_config: AIConfig,
    options: ImproveOptions = ImproveOptions(),
    judge: MutationJudge | None = None,
) -> ImproveReport:
    """Run closed-loop AI test synthesis for ``(source_path, cut_path)``."""
    in_place = options.out_path is None
    dest_path = options.out_path if options.out_path is not None else cut_path
    _check_not_source_path(dest_path, source_path)
    if not options.dry_run:
        _check_safe_write_path(
            dest_path, cut_path.parent, require_within_anchor=in_place
        )

    raw_cut = read_utf8_source(cut_path, keep_newlines=True)
    newline = "\r\n" if "\r\n" in raw_cut else "\n"
    try:
        parsed_suite = parse_cut(raw_cut)
    except CutParseError as exc:
        raise ImproveError(f"invalid .cut suite {cut_path}: {exc}") from exc

    source_text = read_utf8_source(source_path)
    original_lines = split_source_lines(source_text)
    mutant_filter = build_mutant_filter(original_lines, options)
    active_judge: MutationJudge = judge if judge is not None else DefaultMutationJudge()

    with _toolchain_override(options.toolchain):
        problems, raw_outcome, notes = active_judge.run_mutation_analysis(
            source_path, cut_path, options, mutant_filter
        )
        outcome = _validate_baseline_outcome(problems, raw_outcome)

        baseline_killed = outcome.killed + outcome.timeouts
        baseline_scored = baseline_killed + outcome.survived
        targeted = _build_targeted_mutants(outcome, original_lines)
        report = ImproveReport(
            program=str(source_path),
            cut=str(cut_path),
            output_path=str(dest_path),
            dry_run=options.dry_run,
            baseline_score=outcome.score,
            updated_score=outcome.score,
            baseline_killed=baseline_killed,
            baseline_survived=outcome.survived,
            baseline_scored=baseline_scored,
            targeted_mutants=len(targeted),
            notes=list(notes),
        )
        if not targeted:
            report.notes.append("no surviving mutants to kill")
            return report

        engine, command = resolve_cli(ai_config, repo=source_path.parent)
        report.engine = engine
        report.model = ai_config.model

        state = _LoopState(
            source_path=source_path,
            cut_path=cut_path,
            source_text=source_text,
            original_lines=original_lines,
            baseline_cut_text=raw_cut,
            baseline_profiles=tuple(parsed_suite.profiles),
            current_cut_text=raw_cut,
            current_suite=parsed_suite,
            newline=newline,
            existing_names={case.name for case in parsed_suite.test_cases},
            case_count=len(parsed_suite.test_cases),
            remaining={t.mutant_id: t for t in targeted},
            prior_feedback={},
            options=options,
            judge=active_judge,
            report=report,
        )
        _run_synthesis_rounds(state, engine, command, ai_config)

    report.updated_score = _compute_updated_score(report)
    if report.kept:
        report.updated_cut_text = state.current_cut_text
        if not options.dry_run:
            _write_updated_suite(
                dest_path,
                cut_path.parent,
                state.current_cut_text,
                source_path=source_path,
                require_within_anchor=in_place,
            )
            report.wrote_suite = True
    return report


# -- Human-readable formatting ------------------------------------------------


def _fmt_score(score: float | None) -> str:
    return "n/a" if score is None else f"{score * 100:.1f}%"


def format_improve_report(report: ImproveReport) -> str:
    """Format an :class:`ImproveReport` for human-readable console output."""
    lines: list[str] = [
        f"program: {report.program}",
        f"suite:   {report.cut}",
        f"baseline mutation score: {_fmt_score(report.baseline_score)} "
        f"({report.baseline_killed}/{report.baseline_scored} killed, "
        f"{report.baseline_survived} survived)",
    ]
    if report.engine:
        model_part = f" ({report.model})" if report.model else ""
        lines.append(f"ai engine: {report.engine}{model_part}")
    if report.targeted_mutants == 0:
        lines.append("no surviving mutants to kill — suite unchanged.")
        return "\n".join(lines)
    lines.append(
        f"candidates: {report.candidates_proposed} proposed, "
        f"{len(report.kept)} kept, {len(report.rejected)} rejected"
    )
    counts = report.rejection_counts()
    if counts:
        parts = [f"{stage}={count}" for stage, count in sorted(counts.items())]
        lines.append("rejections: " + ", ".join(parts))
    for case in report.kept:
        killed = ", ".join(case.killed_mutant_ids)
        lines.append(f'  + TESTCASE "{case.name}" (killed {killed})')
        if report.dry_run:
            for block_line in split_source_lines(case.cut_block):
                lines.append(f"      {block_line}")
    lines.append(f"updated mutation score:  {_fmt_score(report.updated_score)}")
    if report.wrote_suite and report.output_path:
        lines.append(f"wrote updated suite -> {report.output_path}")
    elif report.dry_run and report.kept:
        lines.append("dry run: suite not modified.")
    else:
        lines.append("no new mutant-killing cases kept — suite unchanged.")
    return "\n".join(lines)
