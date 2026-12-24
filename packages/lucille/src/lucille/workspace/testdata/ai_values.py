"""AI-assisted rule-targeted test-data value synthesis for ``lu testdata --ai``.

Proposes domain-realistic and business-rule-targeted field values via the
configured local AI CLI (Claude Code or GitHub Copilot, through
:mod:`lucille.core.ai`), then validates every proposed dataset, field name,
key-protection boundary, COBOL PICTURE/USAGE constraint, and encoding check
against Lucille's deterministic copybook layouts before injecting values into
the generated rows.

All copybook framing, cross-file key linking, unique-key settling, PII
``--mask``, and fixed-length EBCDIC/ASCII encoding remain 100% deterministic.
Validated scenarios are cached per dataset under ``<out>/.cache/ai-values.json``
keyed by dataset name, layout hash, business-rules hash, engine, model, and
:data:`AI_VALUES_VERSION`, persisted after each batch so earlier batches survive
mid-run failures.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import struct
import tempfile
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Context, Decimal, InvalidOperation, Overflow
from pathlib import Path
from typing import Any

from lucille.cobol import api as cobol_api
from lucille.core import atomic_write
from lucille.core.ai import (
    AIConfig,
    StructuredRequest,
    prompt_budget,
    resolve_cli,
    run_structured,
)
from lucille.core.paths import is_within_directory
from lucille.scan import api as scan_api
from lucille.workspace.testdata import build as build_module
from lucille.workspace.testdata import plan as plan_module

logger = logging.getLogger(__name__)

#: Bumped whenever the prompt or cache entry shape changes.
AI_VALUES_VERSION = 1
#: Default datasets per AI CLI call.
DEFAULT_BATCH_SIZE = 10
#: Cache file stored under the testdata output folder.
CACHE_FILE = Path(".cache") / "ai-values.json"
#: Maximum scanned business rules included per dataset prompt.
MAX_RULES_PER_DATASET = 60
#: Maximum AI scenarios stored per dataset.
MAX_SCENARIOS_PER_DATASET = 15
#: Maximum character lengths kept for AI provenance text.
MAX_REF_CHARS = 80
MAX_DESC_CHARS = 200

_EXACT = Context(prec=1000)
_MAX_SCALED_DIGITS = 1000

_OVERLAY_SELECTOR_RE = re.compile(
    r";\s*every record is\s+([A-Z0-9][A-Z0-9_-]*)\b.*,\s*the type\s+",
    re.IGNORECASE,
)
_ANSI_ESCAPE_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-_]"
)
_UNSAFE_CTRL_RE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f"
    r"\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]"
)
_CSV_FORMULA_PREFIXES: tuple[str, ...] = ("=", "+", "@", "\t", "\r")

_UNEDITABLE_USAGES: frozenset[str] = frozenset(
    {
        "INDEX",
        "POINTER",
        "PROCEDURE-POINTER",
        "FUNCTION-POINTER",
        "OBJECT-REFERENCE",
        "BINARY-CHAR",
        "BINARY-SHORT",
        "BINARY-LONG",
        "BINARY-DOUBLE",
        "FLOAT-EXTENDED",
    }
)
_BINARY_USAGES: frozenset[str] = frozenset({"COMP", "COMP-4", "COMP-5", "BINARY"})
_SINGLE_FLOAT_USAGES: frozenset[str] = frozenset({"COMP-1", "FLOAT-SHORT"})
_FLOAT_USAGES: frozenset[str] = frozenset(
    {"COMP-1", "COMP-2", "FLOAT-SHORT", "FLOAT-LONG"}
)
_PROBE_ENCODING = cobol_api.EncodingOptions(charset=cobol_api.Charset.EBCDIC)

AI_VALUES_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "datasets": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "dataset": {"type": "string"},
                    "scenarios": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "rule_ref": {"type": "string"},
                                "description": {"type": "string"},
                                "fields": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "name": {"type": "string"},
                                            "value": {"type": "string"},
                                        },
                                        "required": ["name", "value"],
                                    },
                                },
                            },
                            "required": ["rule_ref", "description", "fields"],
                        },
                    },
                },
                "required": ["dataset", "scenarios"],
            },
        }
    },
    "required": ["datasets"],
}

_AI_INSTRUCTIONS = (
    "You synthesize rule-targeted and domain-realistic mainframe test-data "
    "scenarios strictly from Lucille's copybook layouts and scanned business "
    "rules. For each dataset:\n"
    "1. Copy its exact 'dataset' name verbatim.\n"
    "2. Propose concise scenarios covering business-rule branches, boundaries, "
    "level-88 conditions, error conditions, and realistic domain values.\n"
    "3. Propose values ONLY for field names listed under 'Editable fields'. "
    "Never include locked key/linked fields or invent field names.\n"
    "4. Respect every field's COBOL PICTURE, sign, integer/decimal digits, "
    "maximum length, and digits-only requirement. Return numeric values as "
    "plain decimal strings (e.g. '125.50', '-10.00', '0') without currency "
    "symbols or commas."
)
_COPILOT_OVERHEAD_CHARS = (
    len(_AI_INSTRUCTIONS) + len(json.dumps(AI_VALUES_SCHEMA)) + 256
)


@dataclass(frozen=True)
class RuleRecord:
    """One deterministic business rule read from the scan database."""

    program: str
    kind: str
    text: str
    line: int | None
    paragraph: str
    copybook: str


@dataclass(frozen=True)
class DBContext:
    """Scan-database facts loaded inside ``read_snapshot`` before closing DB."""

    rules_by_dataset: dict[str, list[RuleRecord]] = field(default_factory=dict)
    file_hashes: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class EditableField:
    """One non-key, non-linked elementary field AI may propose values for."""

    index: int
    spec: Any
    column: str
    digits_only: bool
    span: tuple[int, int]


@dataclass(frozen=True)
class DatasetTarget:
    """One planned dataset prepared for AI scenario synthesis."""

    layout: plan_module.Layout
    fields: list[EditableField]
    by_name: dict[str, EditableField]
    locked_names: list[str]
    rules: list[RuleRecord]
    layout_sha: str
    rules_sha: str
    digest: str


@dataclass(frozen=True)
class AppliedScenario:
    """One validated scenario applied to a dataset row."""

    rule_ref: str
    description: str
    fields: dict[str, str]
    overrides: dict[int, str]


@dataclass
class AIValuesReport:
    """Summary of one ``lu testdata --ai`` synthesis run."""

    engine: str
    model: str | None = None
    datasets_enriched: int = 0
    cached: int = 0
    batches: int = 0
    scenarios_applied: int = 0
    values_accepted: int = 0
    values_rejected: int = 0
    rejected_datasets: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    scenarios_by_dataset: dict[str, list[AppliedScenario]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine": self.engine,
            "model": self.model,
            "datasets_enriched": self.datasets_enriched,
            "cached": self.cached,
            "batches": self.batches,
            "scenarios_applied": self.scenarios_applied,
            "values_accepted": self.values_accepted,
            "values_rejected": self.values_rejected,
            "rejected_datasets": list(self.rejected_datasets),
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class AIValuesPlan:
    """Validated row overrides and provenance report for ``build()``."""

    row_overrides: dict[str, list[dict[int, str]]]
    report: AIValuesReport


# -- Database snapshot loading ------------------------------------------------


def _query_rows(
    con: scan_api.DbConnection, sql: str, params: Iterable[Any] = ()
) -> list[Any]:
    try:
        with scan_api.guarded_read(con, "testdata_ai_read"):
            return list(con.execute(sql, tuple(params)).fetchall())
    except scan_api.DB_ERRORS as exc:
        logger.debug(
            "ignoring missing optional scan table/query: %s", exc, exc_info=True
        )
        return []


def _dataset_file_ids(
    layout: plan_module.Layout,
    by_path: Mapping[str, int],
    by_name: Mapping[str, list[int]],
) -> list[int]:
    ids: list[int] = []
    seen: set[int] = set()
    primary = by_path.get(layout.path)
    if primary is not None:
        seen.add(primary)
        ids.append(primary)
    for reader in layout.readers:
        for fid in by_name.get(reader.upper(), ()):
            if fid not in seen:
                seen.add(fid)
                ids.append(fid)
    return ids


def load_db_context(con: scan_api.DbConnection, plan: plan_module.Plan) -> DBContext:
    """Read business rules and file hashes for *plan* inside an open snapshot."""
    file_rows = _query_rows(con, "SELECT id, path, name, sha256 FROM files")
    by_path: dict[str, int] = {}
    by_name: dict[str, list[int]] = {}
    id_to_name: dict[int, str] = {}
    file_hashes: dict[str, str] = {}
    for file_id, path, name, sha256 in file_rows:
        fid = int(file_id)
        path_s = str(path or "")
        name_s = str(name or "")
        by_path[path_s] = fid
        by_name.setdefault(name_s.upper(), []).append(fid)
        id_to_name[fid] = name_s
        file_hashes[path_s] = str(sha256 or "")

    rules_by_file: dict[int, list[RuleRecord]] = {}
    for file_id, kind, text, line, paragraph, copybook in _query_rows(
        con,
        "SELECT file_id, kind, text, line, paragraph, copybook "
        "FROM business_rules ORDER BY file_id, seq",
    ):
        fid = int(file_id)
        rules_by_file.setdefault(fid, []).append(
            RuleRecord(
                program=id_to_name.get(fid, ""),
                kind=str(kind or ""),
                text=str(text or ""),
                line=int(line) if line is not None else None,
                paragraph=str(paragraph or ""),
                copybook=str(copybook or ""),
            )
        )

    rules_by_dataset: dict[str, list[RuleRecord]] = {}
    for layout in plan.layouts:
        collected: list[RuleRecord] = []
        for fid in _dataset_file_ids(layout, by_path, by_name):
            collected.extend(rules_by_file.get(fid, ()))
        collected.sort(key=lambda r: (r.program, r.line or 0, r.kind, r.text))
        rules_by_dataset[layout.dataset] = collected[:MAX_RULES_PER_DATASET]

    return DBContext(rules_by_dataset=rules_by_dataset, file_hashes=file_hashes)


# -- Layout inspection & key-safety classification ----------------------------


def _normalized_usage(spec: Any) -> str:
    return (
        str(getattr(spec, "usage", "DISPLAY") or "DISPLAY")
        .upper()
        .replace("COMPUTATIONAL", "COMP")
    )


def _protected_spans(
    layout: plan_module.Layout, plan: plan_module.Plan
) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    if layout.key is not None:
        spans.append(layout.key)
    for link in plan.links:
        for col in (link.source, link.target):
            if col.dataset == layout.dataset:
                spans.append((col.offset, col.length))
    spans.extend(plan.unique.get(layout.dataset, ()))
    for path in plan.paths:
        if path.base == layout.dataset:
            spans.append((path.offset, path.length))
    return spans


def _overlaps(span: tuple[int, int], protected: Sequence[tuple[int, int]]) -> bool:
    off, length = span
    return any(
        off < p_off + p_len and p_off < off + length for p_off, p_len in protected
    )


def _overlay_selectors(caveats: Sequence[str]) -> set[str]:
    """Record-type discriminator field names pinned by ``CopybookDataGenerator._numeric_overlay``."""
    names: set[str] = set()
    for caveat in caveats:
        match = _OVERLAY_SELECTOR_RE.search(caveat)
        if match:
            names.add(match.group(1).upper())
    return names


def _build_field_index(
    editable: Sequence[EditableField], name_counts: Counter[str]
) -> dict[str, EditableField]:
    by_name: dict[str, EditableField] = {}
    for ef in editable:
        by_name[ef.column.upper()] = ef
        if not getattr(ef.spec, "subscripts", ()):
            qname = str(getattr(ef.spec, "qualified_name", "") or "").upper()
            if qname:
                by_name.setdefault(qname, ef)
        short = str(ef.spec.name).upper()
        if name_counts[short] == 1:
            by_name.setdefault(short, ef)
    return by_name


def _classify_fields(
    table: build_module.Table,
    plan: plan_module.Plan,
    *,
    mask_pii: bool = False,
) -> tuple[list[EditableField], list[str], dict[str, EditableField]]:
    dataset = table.layout.dataset
    protected = _protected_spans(table.layout, plan)
    digit_spans = {
        (col.offset, col.length) for col in plan.digits if col.dataset == dataset
    }
    pii_indices = (
        set(cobol_api.classify_fields(table.data.fields)) if mask_pii else set()
    )
    selectors = _overlay_selectors(getattr(table.data, "caveats", ()))
    editable: list[EditableField] = []
    locked: list[str] = []
    name_counts: Counter[str] = Counter()

    for spec in table.data.fields:
        if not getattr(spec, "is_filler", False):
            name_counts[str(spec.name).upper()] += 1

    for idx, (spec, span) in enumerate(
        zip(table.data.fields, table.spans, strict=True)
    ):
        if getattr(spec, "is_filler", False) or span[1] <= 0:
            continue
        is_locked = (
            _normalized_usage(spec) in _UNEDITABLE_USAGES
            or _overlaps(span, protected)
            or idx in pii_indices
            or str(spec.name).upper() in selectors
        )
        if is_locked:
            locked.append(str(spec.column))
            continue
        editable.append(
            EditableField(
                index=idx,
                spec=spec,
                column=str(spec.column),
                digits_only=span in digit_spans,
                span=span,
            )
        )

    return editable, locked, _build_field_index(editable, name_counts)


def _layout_hash(
    layout: plan_module.Layout,
    editable: Sequence[EditableField],
    locked: Sequence[str],
    plan: plan_module.Plan,
    file_hashes: Mapping[str, str],
) -> str:
    field_rows = [
        {
            "column": ef.column,
            "picture": ef.spec.picture,
            "usage": _normalized_usage(ef.spec),
            "category": str(ef.spec.category),
            "size": ef.spec.size,
            "int": ef.spec.integer_digits,
            "dec": ef.spec.decimal_digits,
            "signed": ef.spec.is_signed,
            "cond": list(ef.spec.condition_values or ()),
            "digits_only": ef.digits_only,
            "span": list(ef.span),
        }
        for ef in editable
    ]
    copybook_hashes = sorted(
        (cp, file_hashes.get(cp, "")) for cp in plan.copybooks.get(layout.path, ())
    )
    blob = json.dumps(
        {
            "dataset": layout.dataset,
            "record": layout.record,
            "program_sha": file_hashes.get(layout.path, ""),
            "copybooks": copybook_hashes,
            "locked": list(locked),
            "fields": field_rows,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:24]


def _rules_hash(rules: Sequence[RuleRecord]) -> str:
    payload = [
        (r.program, r.kind, r.text, r.line, r.paragraph, r.copybook) for r in rules
    ]
    blob = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(blob).hexdigest()[:24]


def _text_max_chars(spec: Any) -> int:
    char_pos = int(getattr(spec, "character_positions", 0) or 0)
    return char_pos if char_pos > 0 else int(spec.size)


def _field_line(ef: EditableField) -> str:
    spec = ef.spec
    pic = spec.picture or "NONE"
    usage = _normalized_usage(spec)
    cat = str(spec.category)
    parts = [f"  - {ef.column}", f"PIC {pic}", f"USAGE {usage}", cat]
    if cat in ("numeric", "numeric-edited"):
        sign = "signed" if spec.is_signed else "unsigned"
        parts.append(f"{sign}, {spec.integer_digits} int, {spec.decimal_digits} dec")
    else:
        parts.append(f"max_len={_text_max_chars(spec)}")
    if ef.digits_only:
        parts.append("digits-only")
    cond = list(spec.condition_values or ())
    if cond:
        shown = ", ".join(repr(str(v)) for v in cond[:12])
        parts.append(f"88-values: {shown}")
    return " | ".join(parts)


def _dataset_digest(
    layout: plan_module.Layout,
    editable: Sequence[EditableField],
    locked: Sequence[str],
    rules: Sequence[RuleRecord],
    max_scenarios: int,
) -> str:
    lines = [
        f"### DATASET: {layout.dataset}",
        f"- Record: {layout.record} (program: {layout.program}, "
        f"length: {layout.length} bytes, up to {max_scenarios} scenarios)",
        "- Editable fields (use ONLY these exact field names):",
        *(_field_line(ef) for ef in editable),
    ]
    if locked:
        lines.append(
            f"- Locked key/linked fields (DO NOT include): {', '.join(locked[:20])}"
        )
    if rules:
        readers = ", ".join(layout.readers or [layout.program])
        lines.append(f"- Business rules from reading programs ({readers}):")
        for rule in rules[:MAX_RULES_PER_DATASET]:
            loc = f":L{rule.line}" if rule.line else ""
            meta = ", ".join(p for p in (rule.kind, rule.paragraph) if p)
            lines.append(f"  - [{rule.program}{loc}] ({meta}): {rule.text}")
    return "\n".join(lines)


def _has_key_misfit(layout: plan_module.Layout, table: build_module.Table) -> bool:
    """True when *table* cannot hold *layout*'s RECORD KEY (mirrors ``build._key_misfit``)."""
    if layout.key is None:
        return False
    start, end = layout.key[0], sum(layout.key)
    if end <= table.length:
        return False
    return not (start >= table.length and end <= layout.lrecl and layout.key_text)


def _build_targets(
    plan: plan_module.Plan,
    context: DBContext,
    seed: int,
    max_scenarios: int,
    *,
    mask_pii: bool = False,
) -> list[DatasetTarget]:
    targets: list[DatasetTarget] = []
    for number, layout in enumerate(plan.layouts):
        try:
            table = build_module.generate(layout, plan.root, 1, seed + number)
        except build_module.MockDataError as exc:
            logger.debug(
                "skipping %s for AI synthesis: %s", layout.dataset, exc, exc_info=True
            )
            continue
        if _has_key_misfit(layout, table):
            continue
        editable, locked, by_name = _classify_fields(table, plan, mask_pii=mask_pii)
        if not editable:
            continue
        rules = list(context.rules_by_dataset.get(layout.dataset, ()))
        targets.append(
            DatasetTarget(
                layout=layout,
                fields=editable,
                by_name=by_name,
                locked_names=locked,
                rules=rules,
                layout_sha=_layout_hash(
                    layout, editable, locked, plan, context.file_hashes
                ),
                rules_sha=_rules_hash(rules),
                digest=_dataset_digest(layout, editable, locked, rules, max_scenarios),
            )
        )
    return targets


# -- Strict PIC validation & coercion -----------------------------------------


def _coerce_raw(raw: Any) -> str | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        text = str(raw)
    elif isinstance(raw, float):
        if not math.isfinite(raw):
            return None
        text = str(Decimal(str(raw)))
    elif isinstance(raw, str):
        text = raw
    else:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return None
    return text


def _stored_digits(spec: Any) -> int:
    int_digits = int(getattr(spec, "integer_digits", 0) or 0)
    dec_digits = int(getattr(spec, "decimal_digits", 0) or 0)
    scaling = int(getattr(spec, "scaling_positions", 0) or 0)
    return int_digits + dec_digits - abs(scaling)


def _fits_binary(scaled: int, spec: Any, stored: int | None = None) -> bool:
    digits = max(1, _stored_digits(spec) if stored is None else stored)
    width = 2 if digits <= 4 else (4 if digits <= 9 else 8)
    bits = width * 8
    if spec.is_signed:
        bound = 1 << (bits - 1)
        return -bound <= scaled < bound
    return 0 <= scaled < (1 << bits)


def _parse_decimal(text: str, *, signed: bool) -> Decimal | None:
    stripped = text.strip()
    if not stripped or not stripped.isascii() or "_" in stripped:
        return None
    try:
        value = Decimal(stripped)
    except (InvalidOperation, ValueError):
        return None
    if not value.is_finite():
        return None
    if not signed and (value < 0 or value.is_signed()):
        return None
    return Decimal(0) if value == 0 else value


def _format_numeric(value: Decimal, dec_digits: int) -> str | None:
    if dec_digits > 0:
        try:
            quant = Decimal(10) ** (-dec_digits)
            return f"{value.quantize(quant, context=_EXACT):f}"
        except (InvalidOperation, Overflow):
            return None
    return str(int(value))


def _validate_numeric(spec: Any, text: str, usage: str) -> str | None:
    value = _parse_decimal(text, signed=bool(spec.is_signed))
    if value is None:
        return None
    int_digits = int(getattr(spec, "integer_digits", 0) or 0)
    dec_digits = int(getattr(spec, "decimal_digits", 0) or 0)
    scaling = int(getattr(spec, "scaling_positions", 0) or 0)
    if value and abs(value.adjusted() + dec_digits) >= _MAX_SCALED_DIGITS:
        return None
    try:
        scaled_dec = value.scaleb(dec_digits, context=_EXACT)
        if scaled_dec != scaled_dec.to_integral_value(context=_EXACT):
            return None
    except (InvalidOperation, Overflow):
        return None
    scaled_int = int(scaled_dec)
    if scaling > 0 and scaled_int % (10**scaling) != 0:
        return None
    stored = int_digits + dec_digits - abs(scaling)
    unit_val = scaled_int // (10**scaling) if scaling > 0 else scaled_int
    if stored <= 0 or abs(unit_val) >= 10**stored:
        return None
    if usage in _BINARY_USAGES and not _fits_binary(unit_val, spec, stored):
        return None
    return _format_numeric(value, dec_digits)


def _validate_float(text: str, usage: str) -> str | None:
    stripped = text.strip()
    if not stripped or not stripped.isascii() or "_" in stripped:
        return None
    try:
        fval = float(stripped)
    except ValueError:
        return None
    if not math.isfinite(fval):
        return None
    fmt = ">f" if usage in _SINGLE_FLOAT_USAGES else ">d"
    try:
        struct.pack(fmt, fval)
    except OverflowError:
        return None
    return stripped


def _validate_text(spec: Any, text: str, *, cat: str, digits_only: bool) -> str | None:
    max_len = _text_max_chars(spec)
    if len(text) > max_len:
        return None
    if digits_only:
        if not text or not text.isascii() or not text.isdigit():
            return None
        return text.zfill(max_len)
    stripped = text.lstrip(" ")
    if stripped and stripped[0] in _CSV_FORMULA_PREFIXES:
        return None
    if cat == "alphabetic" and any(
        ch != " " and not ("A" <= ch <= "Z" or "a" <= ch <= "z") for ch in text
    ):
        return None
    try:
        text.encode("cp037")
    except UnicodeEncodeError:
        return None
    return text


def validate_field_value(ef: EditableField, raw: Any) -> str | None:
    """Validate and coerce *raw* against *ef*'s COBOL PICTURE, USAGE, and encoder."""
    text = _coerce_raw(raw)
    if text is None:
        return None
    spec = ef.spec
    cat = str(getattr(spec, "category", "")).lower()
    usage = _normalized_usage(spec)
    if cat == "float" or usage in _FLOAT_USAGES:
        coerced = _validate_float(text, usage)
    elif cat in ("numeric", "numeric-edited"):
        coerced = _validate_numeric(spec, text, usage)
    else:
        coerced = _validate_text(spec, text, cat=cat, digits_only=ef.digits_only)
    if coerced is None:
        return None
    try:
        cobol_api.encode_record([spec], [coerced], _PROBE_ENCODING)
    except cobol_api.CopybookLayoutError as exc:
        logger.debug(
            "rejecting unencodable AI value for %s: %s", ef.column, exc, exc_info=True
        )
        return None
    return coerced


# -- Cache hygiene & persistence ----------------------------------------------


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
        if part == "..":
            cur = cur.parent
            continue
        cur = cur / part
        if cur.is_symlink():
            if idx < last and cur in skip_symlinks:
                cur = cur.resolve()
                continue
            raise OSError(f"refusing to follow symlink in {label}: {cur}")
    return cur


def check_safe_dir(out: Path) -> None:
    """Refuse a symlink at *out* or any uncollapsed intermediate segment."""
    if out.is_symlink():
        raise OSError(f"refusing to follow symlink output directory: {out}")
    if out.is_absolute():
        _walk_uncollapsed(
            Path(out.anchor),
            out.parts[1:],
            label=f"output path {out}",
            skip_symlinks=_os_ancestor_symlinks(),
        )
        return
    resolved_cwd = Path.cwd().resolve()
    _walk_uncollapsed(resolved_cwd, out.parts, label=f"output path {out}")
    abs_cwd = Path(os.path.abspath(Path.cwd()))
    abs_out = Path(os.path.abspath(out))
    if abs_out.is_relative_to(abs_cwd) and not is_within_directory(abs_out, abs_cwd):
        raise OSError(f"output path escapes {abs_cwd}: {out}")


def _check_safe_cache_path(path: Path, out: Path) -> None:
    """Refuse symlinks or escapes on *out* or anywhere between *out* and *path*."""
    check_safe_dir(out)
    try:
        rel = path.relative_to(out)
    except ValueError as exc:
        raise OSError(f"cache path escapes {out}: {path}") from exc
    _walk_uncollapsed(out.resolve(), rel.parts, label=f"cache path under {out}")
    if not is_within_directory(path, out):
        raise OSError(f"cache path escapes {out}: {rel}")


def _cache_key(
    dataset: str,
    layout_sha: str,
    rules_sha: str,
    engine: str,
    model: str | None,
    max_scenarios: int = MAX_SCENARIOS_PER_DATASET,
    *,
    mask_pii: bool = False,
) -> str:
    blob = json.dumps(
        {
            "v": AI_VALUES_VERSION,
            "dataset": dataset,
            "layout_sha": layout_sha,
            "rules_sha": rules_sha,
            "engine": engine,
            "model": model or "",
            "max_scenarios": max_scenarios,
            "mask_pii": mask_pii,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _load_cache(path: Path, out: Path) -> dict[str, dict[str, Any]]:
    _check_safe_cache_path(path, out)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.debug(
            "ignoring unreadable testdata AI cache %s: %s", path, exc, exc_info=True
        )
        return {}
    if not isinstance(raw, dict) or raw.get("version") != AI_VALUES_VERSION:
        return {}
    entries = raw.get("entries")
    return dict(entries) if isinstance(entries, dict) else {}


def _save_cache(path: Path, entries: dict[str, dict[str, Any]], out: Path) -> None:
    _check_safe_cache_path(path, out)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": AI_VALUES_VERSION, "entries": entries}
    atomic_write.write_text(
        path,
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )


# -- Response validation, batching, and orchestration -------------------------


def _strip_unsafe_chars(text: str) -> str:
    """Strip ANSI escape sequences, C0/DEL/C1 controls, and Unicode bidi overrides."""
    return _UNSAFE_CTRL_RE.sub("", _ANSI_ESCAPE_RE.sub("", text))


def _clean_text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = _strip_unsafe_chars(value)
    return " ".join(cleaned.split())[:limit].rstrip()


def _validate_scenario_fields(
    raw_fields: Any,
    target: DatasetTarget,
) -> tuple[dict[str, str], dict[int, str], int]:
    if not isinstance(raw_fields, list):
        return {}, {}, 0
    fields_map: dict[str, str] = {}
    overrides: dict[int, str] = {}
    rejected = 0
    for item in raw_fields:
        if not isinstance(item, dict):
            rejected += 1
            continue
        name = str(item.get("name") or "").strip().upper()
        ef = target.by_name.get(name)
        if ef is None:
            rejected += 1
            continue
        coerced = validate_field_value(ef, item.get("value"))
        if coerced is None:
            rejected += 1
            continue
        fields_map[ef.column] = coerced
        overrides[ef.index] = coerced
    return fields_map, overrides, rejected


def _validate_scenarios(
    raw_scenarios: Any,
    target: DatasetTarget,
) -> tuple[list[AppliedScenario], int]:
    if not isinstance(raw_scenarios, list):
        return [], 0
    valid: list[AppliedScenario] = []
    rejected = 0
    for raw in raw_scenarios[:MAX_SCENARIOS_PER_DATASET]:
        if not isinstance(raw, dict):
            continue
        fields_map, overrides, bad = _validate_scenario_fields(
            raw.get("fields"), target
        )
        rejected += bad
        if not overrides:
            continue
        valid.append(
            AppliedScenario(
                rule_ref=_clean_text(raw.get("rule_ref"), MAX_REF_CHARS),
                description=_clean_text(raw.get("description"), MAX_DESC_CHARS),
                fields=fields_map,
                overrides=overrides,
            )
        )
    return valid, rejected


def _cached_scenarios(
    entry: Any,
    expected_key: str,
    target: DatasetTarget,
) -> tuple[list[AppliedScenario] | None, int]:
    if not isinstance(entry, dict) or entry.get("key") != expected_key:
        return None, 0
    raw_scenarios = entry.get("scenarios")
    if not isinstance(raw_scenarios, list):
        return None, 0
    valid, rejected = _validate_scenarios(raw_scenarios, target)
    return (valid, rejected) if valid else (None, rejected)


def _serialize_scenarios(scenarios: Sequence[AppliedScenario]) -> list[dict[str, Any]]:
    return [
        {
            "rule_ref": s.rule_ref,
            "description": s.description,
            "fields": [{"name": k, "value": v} for k, v in s.fields.items()],
        }
        for s in scenarios
    ]


def _truncate_digest(text: str, budget: int) -> str:
    if len(text) <= budget:
        return text
    cutoff = max(0, budget - 20)
    return text[:cutoff].rstrip() + "\n... (truncated)"


def _chunk_by_budget(
    targets: list[DatasetTarget], batch_size: int, budget: int
) -> list[list[DatasetTarget]]:
    step = max(1, batch_size)
    batches: list[list[DatasetTarget]] = []
    cur: list[DatasetTarget] = []
    cur_chars = 0
    for target in targets:
        block_len = min(len(target.digest), budget) + 2
        if cur and (len(cur) >= step or cur_chars + block_len > budget):
            batches.append(cur)
            cur = []
            cur_chars = 0
        cur.append(target)
        cur_chars += block_len
    if cur:
        batches.append(cur)
    return batches


def _record_applied(
    dataset: str,
    scenarios: list[AppliedScenario],
    rows: int,
    report: AIValuesReport,
    row_overrides: dict[str, list[dict[int, str]]],
) -> None:
    applied = scenarios[:rows]
    report.scenarios_applied += len(applied)
    report.values_accepted += sum(len(s.overrides) for s in applied)
    report.scenarios_by_dataset[dataset] = applied
    row_overrides[dataset] = [s.overrides for s in applied]


def _apply_batch(
    data: dict[str, Any],
    batch: Sequence[DatasetTarget],
    keys: Mapping[str, str],
    *,
    rows: int,
    engine: str,
    model: str | None,
    cache: dict[str, dict[str, Any]],
    report: AIValuesReport,
    row_overrides: dict[str, list[dict[int, str]]],
) -> int:
    raw_datasets = data.get("datasets")
    if not isinstance(raw_datasets, list):
        report.warnings.append("AI response omitted a 'datasets' list")
        return 0
    by_dataset = {t.layout.dataset.upper(): t for t in batch}
    added = 0
    seen_datasets: set[str] = set()
    for row in raw_datasets:
        if not isinstance(row, dict):
            continue
        raw_ds = row.get("dataset")
        ds_raw = _clean_text(str(raw_ds) if raw_ds is not None else "", MAX_REF_CHARS)
        target = by_dataset.get(ds_raw.upper())
        if target is None:
            report.rejected_datasets.append(ds_raw)
            continue
        dataset = target.layout.dataset
        if dataset in seen_datasets:
            continue
        seen_datasets.add(dataset)
        valid, rejected = _validate_scenarios(row.get("scenarios"), target)
        report.values_rejected += rejected
        if not valid:
            continue
        _record_applied(dataset, valid, rows, report, row_overrides)
        report.datasets_enriched += 1
        cache[dataset] = {
            "key": keys[dataset],
            "engine": engine,
            "model": model,
            "scenarios": _serialize_scenarios(valid),
        }
        added += 1
    return added


def _effective_budget(engine: str) -> int:
    raw = prompt_budget(engine)
    if engine == "copilot":
        return max(2_000, raw - _COPILOT_OVERHEAD_CHARS)
    return raw


def _run_ai_batches(
    pending: list[DatasetTarget],
    *,
    engine: str,
    command: list[str],
    config: AIConfig,
    keys: Mapping[str, str],
    rows: int,
    batch_size: int,
    cache: dict[str, dict[str, Any]],
    cache_path: Path,
    out: Path,
    report: AIValuesReport,
    row_overrides: dict[str, list[dict[int, str]]],
) -> None:
    budget = _effective_budget(engine)
    batches = _chunk_by_budget(pending, batch_size, budget)
    if not batches:
        return
    # Run allow_read=False CLI calls from an empty temporary directory so
    # coding-agent CLIs cannot auto-discover repository dotfiles or configs.
    with tempfile.TemporaryDirectory(prefix="lucille-ai-td-") as isolated_dir:
        isolated_cwd = Path(isolated_dir)
        for batch in batches:
            prompt = "\n\n".join(_truncate_digest(t.digest, budget) for t in batch)
            result = run_structured(
                StructuredRequest(
                    prompt=prompt,
                    instructions=_AI_INSTRUCTIONS,
                    schema=AI_VALUES_SCHEMA,
                    allow_read=False,
                ),
                engine=engine,
                command=command,
                cwd=isolated_cwd,
                model=config.model,
                timeout=config.timeout,
                max_turns=config.max_turns,
            )
            report.batches += 1
            if _apply_batch(
                result.data,
                batch,
                keys,
                rows=rows,
                engine=engine,
                model=config.model,
                cache=cache,
                report=report,
                row_overrides=row_overrides,
            ):
                _save_cache(cache_path, cache, out)


def synthesize_values(
    plan: plan_module.Plan,
    context: DBContext,
    out: Path,
    repo: Path,
    config: AIConfig,
    *,
    rows: int,
    seed: int,
    use_cache: bool = True,
    batch_size: int = DEFAULT_BATCH_SIZE,
    mask_pii: bool = False,
) -> AIValuesPlan:
    """Synthesize and validate rule-targeted row overrides for *plan*."""
    cache_path = out / CACHE_FILE
    _check_safe_cache_path(cache_path, out)
    max_scenarios = min(max(1, rows), MAX_SCENARIOS_PER_DATASET)
    targets = _build_targets(plan, context, seed, max_scenarios, mask_pii=mask_pii)
    if not targets:
        return AIValuesPlan(
            row_overrides={},
            report=AIValuesReport(engine=config.engine, model=config.model),
        )
    engine, command = resolve_cli(config, repo=repo)
    report = AIValuesReport(engine=engine, model=config.model)
    row_overrides: dict[str, list[dict[int, str]]] = {}
    cache = _load_cache(cache_path, out) if use_cache else {}
    keys: dict[str, str] = {}
    pending: list[DatasetTarget] = []

    for target in targets:
        dataset = target.layout.dataset
        key = _cache_key(
            dataset,
            target.layout_sha,
            target.rules_sha,
            engine,
            config.model,
            max_scenarios,
            mask_pii=mask_pii,
        )
        keys[dataset] = key
        hit, bad = _cached_scenarios(cache.get(dataset), key, target)
        report.values_rejected += bad
        if hit is not None:
            _record_applied(dataset, hit, rows, report, row_overrides)
            report.cached += 1
        else:
            pending.append(target)

    _run_ai_batches(
        pending,
        engine=engine,
        command=command,
        config=config,
        keys=keys,
        rows=rows,
        batch_size=batch_size,
        cache=cache,
        cache_path=cache_path,
        out=out,
        report=report,
        row_overrides=row_overrides,
    )

    if pending:
        live = {t.layout.dataset for t in targets}
        pruned = {ds: val for ds, val in cache.items() if ds in live}
        _save_cache(cache_path, pruned, out)

    return AIValuesPlan(row_overrides=row_overrides, report=report)
