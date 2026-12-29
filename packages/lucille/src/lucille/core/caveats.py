"""Structured caveat envelope shared across Lucille languages and reports.

Every Lucille analyzer report keeps its plain-English ``"caveats": list[str]``
key unchanged for backward compatibility. This module provides the structured,
machine-readable companion envelope (:class:`CaveatEnvelope`) and classifier
(:func:`classify_caveat`) using a closed vocabulary (:data:`CAVEAT_KINDS`)
aligned with the MCP response envelope (``lucille.workspace.agent.envelope``).

Zero optional dependencies: standard library only, safe for every layer above
``lucille.core``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

#: Standard dict key under which a serialized :class:`CaveatEnvelope` is stored.
CAVEAT_ENVELOPE_KEY = "caveat_envelope"

#: Closed vocabulary of structured caveat kinds.
#:
#: Includes every report-level kind plus the MCP tool kinds defined in
#: ``lucille.workspace.agent.envelope.CAVEAT_KINDS`` so both CLI reports and
#: agent envelopes share one superset vocabulary.
CAVEAT_KINDS: tuple[str, ...] = (
    # A COPY or EXEC SQL INCLUDE member was not expanded.
    "unresolved-copybook",
    # The parser recovered from syntax/lex errors; part of the unit is missing.
    "partial-parse",
    # One or more statements or clauses could not be parsed and were dropped.
    "dropped-statement",
    # A dynamic CALL target could not be resolved statically.
    "unresolved-dynamic-call",
    # A PERFORM / GO TO / SORT / MERGE procedure target is not defined here.
    "undefined-procedure",
    # A required external or local definition (DDL, PSB, DBD, USING, ...) is absent.
    "missing-definition",
    # A symbol, operand, host variable, or static attribute could not be resolved.
    "unresolved-reference",
    # General catch-all when an analyzer could not check every case.
    "incomplete-analysis",
    # An analyzer raised an error and its partial/empty result was returned.
    "analyzer-failed",
    # A source or companion file could not be read or analyzed.
    "io-error",
    # Result relies on heuristic or best-effort extraction rather than exact AST.
    "heuristic",
    # More than one declaration matched an unqualified/qualified reference.
    "ambiguous-name",
    # A symbol is declared more than once in the same namespace.
    "duplicate-declaration",
    # A location could not be mapped back to a file on disk.
    "unmapped-location",
    # A multi-program source file was narrowed to one program unit.
    "program-unit-selected",
)

_CAVEAT_KIND_SET: frozenset[str] = frozenset(CAVEAT_KINDS)

# Matches an already-tagged caveat formatted by ``caveat_sentence``:
# ``[kind] detail`` or ``[kind] detail -- effect``.
_TAGGED_CAVEAT_RE = re.compile(
    r"^\[(?P<kind>[a-z][a-z0-9-]*)\]\s+(?P<detail>.+?)(?:\s+--\s+(?P<effect>.+))?$",
    re.DOTALL,
)

# Ordered classification rules for plain-English caveat sentences.
# Specific blind-spot families come before broader fallbacks.
_CLASSIFICATION_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    # 1. Unresolved COPY / EXEC SQL INCLUDE / copybook expansion failures.
    (
        re.compile(
            r"\bCOPY\b.+\bnot expanded\b"
            r"|\bCOPY\b.+\bnot found\b"
            r"|\bEXEC\s+SQL\s+INCLUDE\b.+\bnot (?:found|expanded)\b"
            r"|\bcopybook\b.+\b(?:not expanded|not found|failed|unexpanded)\b"
            r"|\bunexpanded\s+copybook",
            re.IGNORECASE,
        ),
        "unresolved-copybook",
    ),
    # 2. Dropped / unparsed statements or clauses.
    (
        re.compile(
            r"\bnot parsed and dropped\b"
            r"|\bdropped from the tree\b"
            r"|\bunparsed tokens?\b.+\bskipped\b"
            r"|\bunsupported statement\b.+\bskipped\b",
            re.IGNORECASE,
        ),
        "dropped-statement",
    ),
    # 3. Partial parse / recovered parse errors.
    (
        re.compile(
            r"\bparsed with \d+ error"
            r"|\bpartial[- ]parse\b"
            r"|\bparse failed\b"
            r"|\bparser recovered\b",
            re.IGNORECASE,
        ),
        "partial-parse",
    ),
    # 4. Unresolved dynamic CALL targets.
    (
        re.compile(
            r"\bdynamic\s+CALL(?:\(s\)|s)?\b"
            r"|\bCALL(?:\(s\)|s)?\b.+\b(?:target program|possible_values)\b"
            r"|\bCALL target(?:\(s\)|s)? not checked\b.+\bknown at run ?time\b",
            re.IGNORECASE,
        ),
        "unresolved-dynamic-call",
    ),
    # 5. Undefined / missing procedure references.
    (
        re.compile(
            r"\bprocedure name(?:\(s\)|s)? referenced but not defined\b"
            r"|\b(?:procedure|paragraph)(?:\(s\)|s)?\b.+\b(?:not defined|undefined)\b"
            r"|\bmissing procedure\b",
            re.IGNORECASE,
        ),
        "undefined-procedure",
    ),
    # 6. File I/O or unreadable file errors (including ``error_caveats``).
    (
        re.compile(
            r":\s*not analyzed \("
            r"|\bcould not (?:be )?(?:read|open)\b"
            r"|\bfile not found\b"
            r"|\bpermission denied\b"
            r"|\bi/?o error\b",
            re.IGNORECASE,
        ),
        "io-error",
    ),
    # 7. Analyzer failures / exceptions.
    (
        re.compile(
            r"\banalyzer failed\b"
            r"|\bfailed to analyze\b"
            r"|\banalyzer raised\b"
            r"|\bparameter direction not classified \([A-Za-z]+Error\)",
            re.IGNORECASE,
        ),
        "analyzer-failed",
    ),
    # 8. Heuristic / best-effort extraction notices.
    (
        re.compile(
            r"\bheuristics?\b"
            r"|\bbest-effort\b"
            r"|\braw argument text with no fixed argument-role shape\b"
            r"|\binferred from the role\b",
            re.IGNORECASE,
        ),
        "heuristic",
    ),
    # 9. Duplicate declarations in the same namespace.
    (
        re.compile(
            r"\bdeclared more than once\b"
            r"|\bduplicate declaration"
            r"|\bdeclared by more than one\b",
            re.IGNORECASE,
        ),
        "duplicate-declaration",
    ),
    # 10. Ambiguous symbol / column / qualifier resolution.
    (
        re.compile(
            r"\bmatched \d+ (?:classified items|groups)\b"
            r"|\bambiguous\b",
            re.IGNORECASE,
        ),
        "ambiguous-name",
    ),
    # 11. Unmapped source-map locations.
    (
        re.compile(
            r"\bunmapped location\b"
            r"|\bsource map could not\b",
            re.IGNORECASE,
        ),
        "unmapped-location",
    ),
    # 12. Multi-unit file narrowed to one program unit.
    (
        re.compile(
            r"\bprogram unit\b.+\b(?:selected|covers one)\b",
            re.IGNORECASE,
        ),
        "program-unit-selected",
    ),
    # 13. Missing local or external definitions (DDL, PSB, DBD, USING, ...).
    (
        re.compile(
            r"\bdeclares no (?:calling interface|USING)\b"
            r"|\bno PROCEDURE DIVISION USING\b"
            r"|\bnot in the (?:DDL|PSB|DBD|scan)\b"
            r"|\bno such field\b"
            r"|\bwith neither a DATA DIVISION item nor a DCLGEN\b"
            r"|\bhost variable(?:\(s\)|s)? not compared\b"
            r"|\bmissing definition\b"
            r"|\bno definition\b"
            r"|\bwith no PICTURE\b"
            r"|\bundeclared\b"
            r"|\bnot declared in anything\b"
            r"|\bspecial registers?\b"
            r"|\bexternal (?:program|callee|call)(?:\(s\)|s)?\b.+\bnot (?:found|checked|analyzed|in the scan)\b",
            re.IGNORECASE,
        ),
        "missing-definition",
    ),
    # 14. Unresolved references, operands, or static values.
    (
        re.compile(
            r"\bMOVE(?:\(s\)| operand(?:\(s\)|s)?)?\b.+\bnot checked\b"
            r"|\bnot known statically\b"
            r"|\bunresolved\b"
            r"|\bnot resolved\b"
            r"|\bcould not resolve\b"
            r"|\bcannot be resolved\b"
            r"|\bno resolvable\b"
            r"|\bdid not match any declared qualifier\b",
            re.IGNORECASE,
        ),
        "unresolved-reference",
    ),
)


@dataclass(frozen=True)
class StructuredCaveat:
    """One machine-readable caveat describing a limit on report completeness."""

    kind: str
    detail: str
    effect: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in _CAVEAT_KIND_SET:
            raise ValueError(f"unknown caveat kind: {self.kind!r}")
        if self.effect is not None:
            object.__setattr__(self, "effect", self.effect.strip() or None)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a plain JSON-ready dictionary."""
        result: dict[str, Any] = {"kind": self.kind, "detail": self.detail}
        if self.effect:
            result["effect"] = self.effect
        return result


@dataclass(frozen=True)
class CaveatEnvelope:
    """Deterministic summary envelope over a sequence of caveats.

    Attributes:
        complete: ``True`` iff ``count == 0`` (no blind spots recorded).
        count: Number of unique structured caveats in ``items``.
        items: Ordered, deduplicated tuple of :class:`StructuredCaveat`.
    """

    complete: bool
    count: int
    items: tuple[StructuredCaveat, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a deterministic JSON-ready dictionary."""
        return {
            "complete": self.complete,
            "count": self.count,
            "items": [item.to_dict() for item in self.items],
        }


def classify_caveat(sentence: str) -> StructuredCaveat:
    """Classify a plain-English caveat *sentence* into a :class:`StructuredCaveat`.

    If *sentence* already carries a valid ``[kind] detail`` (or
    ``[kind] detail -- effect``) prefix, that kind is preserved. Otherwise the
    ordered classification rules map known Lucille caveat families to a specific
    kind in :data:`CAVEAT_KINDS`, falling back to ``"incomplete-analysis"``.
    """
    text = sentence.strip()
    tagged = _TAGGED_CAVEAT_RE.match(text)
    if tagged is not None and tagged.group("kind") in _CAVEAT_KIND_SET:
        effect = tagged.group("effect")
        return StructuredCaveat(
            kind=tagged.group("kind"),
            detail=tagged.group("detail").strip(),
            effect=(effect.strip() or None) if effect else None,
        )
    for pattern, kind in _CLASSIFICATION_RULES:
        if pattern.search(text):
            return StructuredCaveat(kind=kind, detail=text)
    return StructuredCaveat(kind="incomplete-analysis", detail=text)


def _coerce_caveat(entry: object) -> StructuredCaveat | None:
    """Convert one caveat string, mapping, or :class:`StructuredCaveat`."""
    if entry is None:
        return None
    if isinstance(entry, StructuredCaveat):
        return entry
    if isinstance(entry, Mapping):
        raw_kind = entry.get("kind")
        raw_detail = entry.get("detail")
        raw_effect = entry.get("effect")
        detail = str(raw_detail).strip() if raw_detail is not None else ""
        effect = (str(raw_effect).strip() or None) if raw_effect else None
        if not detail:
            return None
        if isinstance(raw_kind, str) and raw_kind in _CAVEAT_KIND_SET:
            return StructuredCaveat(kind=raw_kind, detail=detail, effect=effect)
        return classify_caveat(detail)
    text = str(entry).strip()
    return classify_caveat(text) if text else None


def build_caveat_envelope(caveats: Iterable[object] | None) -> CaveatEnvelope:
    """Build a deterministic :class:`CaveatEnvelope` from raw caveat entries.

    Accepts strings, ``{"kind", "detail", ...}`` mappings, or
    :class:`StructuredCaveat` instances. Preserves first-seen order and drops
    empty entries and exact duplicates.
    """
    items: list[StructuredCaveat] = []
    seen: set[StructuredCaveat] = set()
    for entry in caveats or ():
        structured = _coerce_caveat(entry)
        if structured is not None and structured not in seen:
            seen.add(structured)
            items.append(structured)
    return CaveatEnvelope(
        complete=len(items) == 0,
        count=len(items),
        items=tuple(items),
    )


__all__ = [
    "CAVEAT_ENVELOPE_KEY",
    "CAVEAT_KINDS",
    "CaveatEnvelope",
    "StructuredCaveat",
    "build_caveat_envelope",
    "classify_caveat",
]
