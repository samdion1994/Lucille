"""
Scope expectation guardrail for :class:`~.ast_diff.DiffReport` (``diff --expect``).

Verifies that a structural diff between two versions of a COBOL program stays
within a declared scope (allowed paragraphs/sections, data items, and files)
and declared structural permissions (additions, removals, reorderings, and
optional caveat strictness).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from .ast_diff import DiffChange, DiffReport

__all__ = [
    "DiffExpectation",
    "ExpectReport",
    "ExpectViolation",
    "check_diff_expectations",
    "expectation_from_cli",
    "parse_expect_spec",
]

_STRUCTURAL_ADD_KINDS = frozenset(
    {
        "condition-name-added",
        "data-item-added",
        "data-section-added",
        "division-added",
        "fd-added",
        "file-added",
        "file-select-added",
        "paragraph-added",
        "section-added",
    }
)

_STRUCTURAL_REMOVE_KINDS = frozenset(
    {
        "condition-name-removed",
        "data-item-removed",
        "data-section-removed",
        "division-removed",
        "fd-removed",
        "file-removed",
        "file-select-removed",
        "paragraph-removed",
        "section-removed",
    }
)

_REORDER_KINDS = frozenset(
    {
        "data-item-moved",
        "paragraph-moved",
        "section-moved",
    }
)

_PARAGRAPH_PREFIXES = frozenset({"PARAGRAPH", "PARA", "PROCEDURE", "PROC", "SECTION"})
_DATA_PREFIXES = frozenset({"DATA", "FIELD", "ITEM"})
_FILE_PREFIXES = frozenset({"FILE", "FD", "SELECT"})
_DATA_SECTION_PREFIXES = frozenset(
    {
        "FILE",
        "LINKAGE",
        "LOCAL-STORAGE",
        "REPORT",
        "SCREEN",
        "WORKING-STORAGE",
    }
)

_DISAMBIGUATOR_RE = re.compile(r"#\d+$")

#: Unconditional structural-scope disclaimers emitted by :class:`ProgramDiffer`
#: for every COBOL program with an IDENTIFICATION or ENVIRONMENT DIVISION.
#: These document fixed differ scope rather than input/parse/completeness gaps,
#: so ``--fail-on-caveats`` ignores them and fails only on genuine caveats.
_STRUCTURAL_SCOPE_DISCLAIMERS: frozenset[str] = frozenset(
    {
        "IDENTIFICATION DIVISION content other than PROGRAM-ID "
        "(AUTHOR, DATE-WRITTEN, remarks) is not compared",
        "ENVIRONMENT DIVISION content other than FILE-CONTROL SELECT "
        "entries (CONFIGURATION SECTION, SPECIAL-NAMES, I-O-CONTROL) "
        "is not compared",
    }
)


def _normalize_spec(raw: str) -> str:
    text = raw.strip()
    if "->" in text:
        left, right = text.split("->", 1)
        return f"{left.strip().upper()} -> {right.strip().upper()}"
    return text.upper()


def parse_expect_spec(raw: str) -> tuple[str, str]:
    """Parse one ``--expect`` argument into ``(bucket, name)``.

    Buckets are ``"paragraph"``, ``"data"``, ``"file"``, or ``"any"``.
    Raises :class:`ValueError` on an empty value or unrecognized prefix.
    """
    text = raw.strip()
    if not text:
        raise ValueError("--expect value must not be empty")
    if ":" not in text:
        return "any", _normalize_spec(text)

    prefix_raw, rest = text.split(":", 1)
    prefix = prefix_raw.strip().upper()
    target = rest.strip()
    if not target:
        raise ValueError(f"--expect {raw!r} is missing a symbol name after ':'")

    if prefix in _PARAGRAPH_PREFIXES:
        return "paragraph", _normalize_spec(target)
    if prefix in _DATA_PREFIXES:
        return "data", _normalize_spec(target)
    if prefix == "FILE" and "." in target:
        return "data", _normalize_spec(f"FILE:{target}")
    if prefix in _FILE_PREFIXES:
        return "file", _normalize_spec(target)
    if prefix in _DATA_SECTION_PREFIXES:
        return "data", _normalize_spec(f"{prefix}:{target}")
    raise ValueError(
        f"unknown --expect scope prefix {prefix_raw!r}; "
        "expected paragraph:, data:, file:, or a bare symbol name"
    )


@dataclass(frozen=True)
class DiffExpectation:
    """Declared scope and structural permissions for a program diff."""

    allowed_paragraphs: Sequence[str] = ()
    allowed_data_items: Sequence[str] = ()
    allowed_files: Sequence[str] = ()
    allowed_any: Sequence[str] = ()
    allow_add: bool = False
    allow_remove: bool = False
    allow_reorder: bool = False
    fail_on_caveats: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "allowed_paragraphs",
            tuple(_normalize_spec(v) for v in self.allowed_paragraphs if v.strip()),
        )
        object.__setattr__(
            self,
            "allowed_data_items",
            tuple(_normalize_spec(v) for v in self.allowed_data_items if v.strip()),
        )
        object.__setattr__(
            self,
            "allowed_files",
            tuple(_normalize_spec(v) for v in self.allowed_files if v.strip()),
        )
        object.__setattr__(
            self,
            "allowed_any",
            tuple(_normalize_spec(v) for v in self.allowed_any if v.strip()),
        )

    @property
    def has_scope(self) -> bool:
        """True when any allowed symbol scope list is non-empty."""
        return bool(
            self.allowed_paragraphs
            or self.allowed_data_items
            or self.allowed_files
            or self.allowed_any
        )

    @property
    def has_structural_permissions(self) -> bool:
        """True when any structural change permission flag is enabled."""
        return self.allow_add or self.allow_remove or self.allow_reorder

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed_paragraphs": list(self.allowed_paragraphs),
            "allowed_data_items": list(self.allowed_data_items),
            "allowed_files": list(self.allowed_files),
            "allowed_any": list(self.allowed_any),
            "allow_add": self.allow_add,
            "allow_remove": self.allow_remove,
            "allow_reorder": self.allow_reorder,
            "fail_on_caveats": self.fail_on_caveats,
        }


def expectation_from_cli(
    *,
    expect: Sequence[str] = (),
    expect_paragraphs: Sequence[str] = (),
    expect_data: Sequence[str] = (),
    expect_files: Sequence[str] = (),
    allow_add: bool = False,
    allow_remove: bool = False,
    allow_reorder: bool = False,
    fail_on_caveats: bool = False,
) -> DiffExpectation:
    """Build a :class:`DiffExpectation` from CLI flag values."""
    paragraphs = list(expect_paragraphs)
    data_items = list(expect_data)
    files = list(expect_files)
    any_names: list[str] = []

    for spec in expect:
        bucket, name = parse_expect_spec(spec)
        if bucket == "paragraph":
            paragraphs.append(name)
        elif bucket == "data":
            data_items.append(name)
        elif bucket == "file":
            files.append(name)
        else:
            any_names.append(name)

    return DiffExpectation(
        allowed_paragraphs=tuple(dict.fromkeys(_normalize_spec(p) for p in paragraphs)),
        allowed_data_items=tuple(dict.fromkeys(_normalize_spec(d) for d in data_items)),
        allowed_files=tuple(dict.fromkeys(_normalize_spec(f) for f in files)),
        allowed_any=tuple(dict.fromkeys(_normalize_spec(a) for a in any_names)),
        allow_add=allow_add,
        allow_remove=allow_remove,
        allow_reorder=allow_reorder,
        fail_on_caveats=fail_on_caveats,
    )


@dataclass(frozen=True)
class ExpectViolation:
    """One diff change or caveat that violated a :class:`DiffExpectation`."""

    reason: str
    message: str
    change: DiffChange | None = None
    caveat: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "reason": self.reason,
            "message": self.message,
        }
        if self.change is not None:
            out["change"] = self.change.to_dict()
        if self.caveat is not None:
            out["caveat"] = self.caveat
        return out


@dataclass
class ExpectReport:
    """Result of checking a :class:`~.ast_diff.DiffReport` against expectations."""

    passed: bool
    violations: list[ExpectViolation] = field(default_factory=list)
    in_scope_changes: list[DiffChange] = field(default_factory=list)
    expectation: DiffExpectation = field(default_factory=DiffExpectation)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "violation_count": len(self.violations),
            "in_scope_count": len(self.in_scope_changes),
            "violations": [v.to_dict() for v in self.violations],
            "in_scope_changes": [c.to_dict() for c in self.in_scope_changes],
            "expectation": self.expectation.to_dict(),
        }

    def to_text(self) -> str:
        verdict = "PASSED" if self.passed else "FAILED"
        lines = [
            f"Expectation check: {verdict} "
            f"({len(self.in_scope_changes)} in-scope change(s), "
            f"{len(self.violations)} violation(s))"
        ]
        for violation in self.violations:
            lines.append(f"  [{violation.reason}] {violation.message}")
        return "\n".join(lines)


def _split_data_section(name: str) -> tuple[str | None, str]:
    if ":" not in name:
        return None, name
    prefix, rest = name.split(":", 1)
    upper = prefix.strip().upper()
    if upper in _DATA_SECTION_PREFIXES:
        return upper, rest.strip()
    return None, name


def _clean_data_segments(name: str) -> list[str]:
    _, rest = _split_data_section(name)
    cleaned = rest.strip().upper()
    return [
        _DISAMBIGUATOR_RE.sub("", seg.strip())
        for seg in cleaned.split(".")
        if seg.strip()
    ]


def _match_data_spec(spec: str, symbol: str) -> bool:
    spec_sec, spec_rest = _split_data_section(spec)
    sym_sec, sym_rest = _split_data_section(symbol)
    if spec_sec is not None and sym_sec is not None and spec_sec != sym_sec:
        return False
    spec_segs = _clean_data_segments(spec_rest)
    sym_segs = _clean_data_segments(sym_rest)
    if not spec_segs or not sym_segs:
        return False
    if spec_segs == sym_segs:
        return True
    if len(spec_segs) == 1:
        return spec_segs[0] in sym_segs
    width = len(spec_segs)
    return any(
        sym_segs[i : i + width] == spec_segs for i in range(len(sym_segs) - width + 1)
    )


def _rename_pair(change: DiffChange) -> tuple[str, str] | None:
    if "->" in change.symbol:
        left, right = change.symbol.split("->", 1)
        return left.strip().upper(), right.strip().upper()
    if change.kind.endswith("-renamed") and change.old and change.new:
        return change.old.strip().upper(), change.new.strip().upper()
    return None


def _match_procedure_spec(spec: str, change: DiffChange) -> bool:
    pair = _rename_pair(change)
    if "->" in spec:
        if pair is None:
            return False
        left, right = spec.split("->", 1)
        return pair == (left.strip().upper(), right.strip().upper())

    names = {change.symbol.strip().upper()}
    if pair is not None:
        names.add(pair[0])
        names.add(pair[1])
    return spec in names


def _matches_scope(change: DiffChange, expectation: DiffExpectation) -> bool:
    if change.category == "procedure":
        specs = (*expectation.allowed_paragraphs, *expectation.allowed_any)
        return any(_match_procedure_spec(spec, change) for spec in specs)
    if change.category == "data":
        specs = (*expectation.allowed_data_items, *expectation.allowed_any)
        if any(_match_data_spec(spec, change.symbol) for spec in specs):
            return True
        if expectation.allowed_files:
            return any(
                _match_data_spec(f"FILE:{spec}", change.symbol)
                for spec in expectation.allowed_files
            )
        return False
    if change.category == "file":
        specs = (*expectation.allowed_files, *expectation.allowed_any)
        target = change.symbol.strip().upper()
        return any(spec == target for spec in specs)
    if change.category == "program":
        target = change.symbol.strip().upper()
        return any(spec == target for spec in expectation.allowed_any)
    return False


def _structural_violation(
    change: DiffChange,
    label: str,
    *,
    allowed: bool,
    in_scope: bool,
    scope_ok: bool,
    disallowed_reason: str,
    noun: str,
) -> ExpectViolation | None:
    if allowed:
        if scope_ok:
            return None
        return ExpectViolation(
            reason="out-of-scope",
            message=f"out-of-scope {noun} {label}",
            change=change,
        )
    reason = disallowed_reason if in_scope else "out-of-scope"
    return ExpectViolation(
        reason=reason,
        message=f"unexpected {noun} {label}",
        change=change,
    )


def _violation_for_change(
    change: DiffChange, expectation: DiffExpectation
) -> ExpectViolation | None:
    in_scope = _matches_scope(change, expectation)
    scope_ok = in_scope or not expectation.has_scope
    label = f"[{change.kind}] {change.category} {change.symbol}: {change.detail}"

    if change.kind in _STRUCTURAL_ADD_KINDS:
        return _structural_violation(
            change,
            label,
            allowed=expectation.allow_add,
            in_scope=in_scope,
            scope_ok=scope_ok,
            disallowed_reason="disallowed-add",
            noun="addition",
        )
    if change.kind in _STRUCTURAL_REMOVE_KINDS:
        return _structural_violation(
            change,
            label,
            allowed=expectation.allow_remove,
            in_scope=in_scope,
            scope_ok=scope_ok,
            disallowed_reason="disallowed-remove",
            noun="removal",
        )
    if change.kind in _REORDER_KINDS:
        return _structural_violation(
            change,
            label,
            allowed=expectation.allow_reorder,
            in_scope=in_scope,
            scope_ok=scope_ok,
            disallowed_reason="disallowed-reorder",
            noun="reorder",
        )
    if in_scope:
        return None
    return ExpectViolation(
        reason="out-of-scope",
        message=f"out-of-scope change {label}",
        change=change,
    )


def _is_actionable_caveat(caveat: str) -> bool:
    """False for unconditional ProgramDiffer scope disclaimers."""
    return caveat.strip() not in _STRUCTURAL_SCOPE_DISCLAIMERS


def check_diff_expectations(
    diff_report: DiffReport, expectation: DiffExpectation
) -> ExpectReport:
    """Validate *diff_report* against *expectation*."""
    violations: list[ExpectViolation] = []
    in_scope: list[DiffChange] = []

    caveats_only = (
        expectation.fail_on_caveats
        and not expectation.has_scope
        and not expectation.has_structural_permissions
    )
    if caveats_only:
        in_scope.extend(diff_report.changes)
    else:
        for change in diff_report.changes:
            violation = _violation_for_change(change, expectation)
            if violation is None:
                in_scope.append(change)
            else:
                violations.append(violation)

    if expectation.fail_on_caveats:
        for caveat in diff_report.caveats:
            if not _is_actionable_caveat(caveat):
                continue
            violations.append(
                ExpectViolation(
                    reason="caveat",
                    message=f"diff caveat present (--fail-on-caveats): {caveat}",
                    caveat=caveat,
                )
            )

    return ExpectReport(
        passed=not violations,
        violations=violations,
        in_scope_changes=in_scope,
        expectation=expectation,
    )
