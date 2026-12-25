"""PII and sensitive-field classification and exposure analysis.

Combines COBOL data-name token heuristics with PICTURE/size shape checks so
flag/count/status items (``WS-SSN-FLAG PIC X``, ``WS-CARD-CNT PIC 9(3)``) are
not misclassified as live PII. Used by:

* :class:`PiiAnalyzer` (``lu cobol analyze pii`` and the ``pii-exposure`` lint
  rule): inventories classified fields and flags unmasked ``DISPLAY``,
  ``WRITE``/``REWRITE``, and ``EXEC CICS SEND`` / ``WRITEQ`` exposures.
* :mod:`lucille.cobol.generators.data.masking`: format-preserving masking and
  redaction for ``decode --redact``, ``gen-data --mask``, ``convert --mask``,
  and ``lu testdata --mask``.
* :mod:`lucille.cobol.generators.data.schema`: optional ``x-pii`` metadata on
  generated schemas.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from ..layout.offsets import compute_record_layout, renames_layout
from ..models.ast_base import SourceLocation
from ..models.data_items import CobolDataItem, RenamesItem
from ..models.exec_statements import ExecCicsStatement
from ..models.program import CobolProgram
from ..models.statements import (
    DisplayStatement,
    IORewriteStatement,
    IOWriteStatement,
)
from ..models.walk import own_statements
from .caveats import input_caveats
from .context import ProgramContext


class PiiCategory(StrEnum):
    """Normalized sensitive-data categories."""

    SSN = "ssn"
    PAYMENT_CARD = "payment_card"
    BANK_ACCOUNT = "bank_account"
    DOB = "dob"
    EMAIL = "email"
    PHONE = "phone"
    PERSON_NAME = "person_name"
    ADDRESS = "address"
    SALARY = "salary"
    CREDENTIAL = "credential"
    GOVERNMENT_ID = "government_id"


#: Suffix tokens indicating metadata about a field rather than the PII value.
_NON_PII_SUFFIXES: frozenset[str] = frozenset(
    {
        "FLAG",
        "FLG",
        "IND",
        "INDICATOR",
        "SW",
        "SWITCH",
        "CNT",
        "COUNT",
        "CTR",
        "LEN",
        "LENGTH",
        "SIZE",
        "ERR",
        "ERROR",
        "STAT",
        "STATUS",
        "TYPE",
        "TYP",
        "CODE",
        "CD",
        "MASK",
        "MASKED",
        "REDACTED",
        "HASH",
        "TOKEN",
        "LAST4",
        "SFX",
        "FMT",
        "FORMAT",
        "VALID",
        "VERIFIED",
        "CHECK",
        "CHK",
        "HDR",
        "HEADER",
        "LBL",
        "LABEL",
        "MSG",
    }
)


@dataclass(frozen=True)
class _Rule:
    category: PiiCategory
    exact_tokens: frozenset[str]
    pair_tokens: tuple[tuple[str, str], ...]
    min_size: int
    confidence: str
    reason: str


_RULES: tuple[_Rule, ...] = (
    _Rule(
        category=PiiCategory.SSN,
        exact_tokens=frozenset(
            {
                "SSN",
                "SSNO",
                "SSNUM",
                "SSNBR",
                "SOCSEC",
                "SIN",
                "TIN",
                "CUSTSSN",
                "EMPSSN",
            }
        ),
        pair_tokens=(
            ("SOC", "SEC"),
            ("SOCIAL", "SEC"),
            ("SOCIAL", "SECURITY"),
            ("TAX", "ID"),
            ("TAXPAYER", "ID"),
            ("SS", "NBR"),
            ("SS", "NUM"),
            ("SS", "NO"),
            ("SOC", "NBR"),
        ),
        min_size=9,
        confidence="high",
        reason="tax/social-security identifier name and width",
    ),
    _Rule(
        category=PiiCategory.PAYMENT_CARD,
        exact_tokens=frozenset(
            {
                "PAN",
                "CARDNUM",
                "CARDNO",
                "CARDNBR",
                "CCNUM",
                "CCNO",
                "CCNBR",
                "CVV",
                "CVC",
            }
        ),
        pair_tokens=(
            ("CC", "NUM"),
            ("CC", "NO"),
            ("CC", "NBR"),
            ("CC", "NUMBER"),
            ("CARD", "NUM"),
            ("CARD", "NBR"),
            ("CARD", "NO"),
            ("CARD", "NUMBER"),
            ("CARD", "ID"),
            ("CREDIT", "CARD"),
            ("DEBIT", "CARD"),
            ("ACCT", "CARD"),
            ("PRIMARY", "PAN"),
        ),
        min_size=12,
        confidence="high",
        reason="payment card number name and width",
    ),
    _Rule(
        category=PiiCategory.BANK_ACCOUNT,
        exact_tokens=frozenset({"IBAN", "BIC", "SWIFT", "ROUTING", "ABA"}),
        pair_tokens=(
            ("BANK", "ACCT"),
            ("BANK", "ACCOUNT"),
            ("BANK", "NUM"),
            ("ROUTING", "NUM"),
            ("ROUTING", "NO"),
            ("ACCT", "IBAN"),
            ("EFT", "ACCOUNT"),
            ("EFT", "ACCT"),
        ),
        min_size=8,
        confidence="high",
        reason="bank account / routing identifier name",
    ),
    _Rule(
        category=PiiCategory.DOB,
        exact_tokens=frozenset({"DOB", "BIRTHDATE", "BDATE", "BIRTHDT"}),
        pair_tokens=(
            ("BIRTH", "DATE"),
            ("BIRTH", "DT"),
            ("DATE", "BIRTH"),
            ("DT", "BIRTH"),
            ("BIRTH", "YYYYMMDD"),
            ("BIRTH", "CCYYMMDD"),
            ("BIRTH", "YYMMDD"),
            ("BIRTH", "MMDDYYYY"),
            ("BIRTH", "DDMMYYYY"),
            ("BIRTH", "DAY"),
        ),
        # 4: a packed S9(7) or a Julian 9(5) birth date is one too
        min_size=4,
        confidence="high",
        reason="date-of-birth field name",
    ),
    _Rule(
        # a card's expiry date: masked as a date, as a birth date is
        category=PiiCategory.DOB,
        exact_tokens=frozenset({"CARDEXP"}),
        pair_tokens=(
            ("CARD", "EXP"),
            ("CARD", "EXPIRY"),
            ("CARD", "EXPIRATION"),
            ("CARD", "EXPIRAION"),  # CardDemo's spelling
        ),
        min_size=4,
        confidence="medium",
        reason="payment card expiry date",
    ),
    _Rule(
        category=PiiCategory.EMAIL,
        exact_tokens=frozenset({"EMAIL", "EMAILADDR"}),
        pair_tokens=(("E", "MAIL"), ("EMAIL", "ADDR"), ("EMAIL", "ADDRESS")),
        min_size=6,
        confidence="high",
        reason="email address field name",
    ),
    _Rule(
        category=PiiCategory.PHONE,
        exact_tokens=frozenset(
            {
                "PHONE",
                "PHONENO",
                "PHONENUM",
                "PHONENBR",
                "TEL",
                "TELNO",
                "TELEPHONE",
                "MOBILE",
                "CELLPHONE",
            }
        ),
        pair_tokens=(
            ("PHONE", "NUM"),
            ("PHONE", "NO"),
            ("TEL", "NUM"),
            ("TEL", "NO"),
            ("TEL", "NBR"),
            ("CELL", "PHONE"),
            ("MOBILE", "NUM"),
            ("FAX", "NUM"),
        ),
        min_size=7,
        confidence="medium",
        reason="telephone / mobile number field name",
    ),
    _Rule(
        category=PiiCategory.CREDENTIAL,
        exact_tokens=frozenset(
            {"PASSWD", "PASSWORD", "PWD", "PIN", "PINNUM", "SECRET", "APIKEY"}
        ),
        pair_tokens=(
            ("PASS", "WORD"),
            ("USER", "PASS"),
            ("USER", "PWD"),
            ("ACCESS", "KEY"),
            ("AUTH", "SECRET"),
        ),
        min_size=4,
        confidence="high",
        reason="credential / secret field name",
    ),
    _Rule(
        category=PiiCategory.GOVERNMENT_ID,
        exact_tokens=frozenset(
            {"PASSPORT", "DRIVLIC", "DLNUM", "DLNO", "NATID", "DRIVERSLICENSE"}
        ),
        pair_tokens=(
            ("DRIVERS", "LICENSE"),
            ("DRIVER", "LICENSE"),
            ("DL", "NUM"),
            ("DL", "NO"),
            ("PASSPORT", "NUM"),
            ("PASSPORT", "NO"),
            ("DRIVER", "LIC"),
            ("DRIVERS", "LIC"),
            ("DRV", "LIC"),
            ("DRVR", "LIC"),
            ("DL", "NBR"),
            ("PASSPORT", "NBR"),
            ("NATIONAL", "ID"),
            ("GOV", "ID"),
            ("GOVT", "ID"),
            ("GOVERNMENT", "ID"),
        ),
        min_size=6,
        confidence="high",
        reason="government identifier field name",
    ),
    _Rule(
        category=PiiCategory.SALARY,
        exact_tokens=frozenset(
            {"SALARY", "WAGE", "WAGES", "COMPENSATION", "PAYRATE", "INCOME", "FICO"}
        ),
        pair_tokens=(
            ("CREDIT", "SCORE"),
            ("ANNUAL", "SAL"),
            ("BASE", "SAL"),
            ("GROSS", "PAY"),
            ("NET", "PAY"),
            ("PAY", "RATE"),
            ("EMP", "SAL"),
        ),
        min_size=3,
        confidence="medium",
        reason="salary / compensation / credit score field name",
    ),
    _Rule(
        category=PiiCategory.PERSON_NAME,
        exact_tokens=frozenset(
            {
                "SURNAME",
                "FIRSTNAME",
                "LASTNAME",
                "FULLNAME",
                "MIDNAME",
                "FNAME",
                "LNAME",
                "CUSTNAME",
                "EMPNAME",
            }
        ),
        pair_tokens=(
            ("MAIDEN", "NAME"),
            ("FIRST", "NAME"),
            ("LAST", "NAME"),
            ("FULL", "NAME"),
            ("MIDDLE", "NAME"),
            ("CUST", "NAME"),
            ("CUSTOMER", "NAME"),
            ("EMP", "NAME"),
            ("EMPLOYEE", "NAME"),
            ("HOLDER", "NAME"),
            ("CARDHOLDER", "NAME"),
            ("EMBOSSED", "NAME"),
            ("PERSON", "NAME"),
            ("CLIENT", "NAME"),
            ("F", "NAME"),
            ("L", "NAME"),
            # NM: the usual mainframe short form of NAME
            ("FIRST", "NM"),
            ("LAST", "NM"),
            ("MIDDLE", "NM"),
            ("MID", "NM"),
            ("FULL", "NM"),
            ("CUST", "NM"),
            ("CUSTOMER", "NM"),
            ("EMP", "NM"),
            ("HOLDER", "NM"),
            ("F", "NM"),
            ("L", "NM"),
            ("NAME", "CARD"),  # NAME-ON-CARD
            ("PAYEE", "NAME"),
            ("PAYEE", "NM"),
        ),
        min_size=4,
        confidence="medium",
        reason="personal name field",
    ),
    _Rule(
        category=PiiCategory.ADDRESS,
        exact_tokens=frozenset(
            {"STREET", "ZIP", "ZIPCODE", "POSTAL", "POSTCODE", "ADDR1", "ADDR2"}
        ),
        pair_tokens=(
            ("STREET", "ADDR"),
            ("MAIL", "ADDR"),
            ("HOME", "ADDR"),
            ("CUST", "ADDR"),
            ("EMP", "ADDR"),
            ("ADDR", "LINE"),
            ("ADDRESS", "LINE"),
            ("POSTAL", "CODE"),
            ("ZIP", "CODE"),
            ("STREET", "ADDRESS"),
            ("MAIL", "ADDRESS"),
            ("MAILING", "ADDRESS"),
            ("HOME", "ADDRESS"),
            ("CUST", "ADDRESS"),
            ("CUSTOMER", "ADDRESS"),
            ("EMP", "ADDRESS"),
            ("BILLING", "ADDRESS"),
            ("SHIP", "ADDRESS"),
            ("SHIPPING", "ADDRESS"),
        ),
        min_size=4,
        confidence="medium",
        reason="postal / street address field",
    ),
)

_CICS_OUTPUT_COMMANDS: frozenset[str] = frozenset(
    {"SEND", "WRITEQ", "WRITE", "REWRITE"}
)


@dataclass(frozen=True)
class PiiClassification:
    """One data item classified as PII or sensitive."""

    field_name: str
    qualified_name: str
    category: PiiCategory
    confidence: str
    reason: str
    picture: str | None = None
    usage: str | None = None
    line: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "field_name": self.field_name,
            "qualified_name": self.qualified_name,
            "category": self.category.value,
            "confidence": self.confidence,
            "reason": self.reason,
            "picture": self.picture,
            "usage": self.usage,
            "line": self.line,
        }


@dataclass(frozen=True)
class PiiExposure:
    """A statement that outputs a classified PII field without masking."""

    field_name: str
    category: PiiCategory
    sink: str
    severity: str
    message: str
    line: int
    paragraph: str | None = None
    location: SourceLocation | None = None
    qualified_name: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "field_name": self.field_name,
            "qualified_name": self.qualified_name or self.field_name,
            "category": self.category.value,
            "sink": self.sink,
            "severity": self.severity,
            "message": self.message,
            "line": self.line,
            "paragraph": self.paragraph,
        }


@dataclass
class PiiReport:
    """Result of :class:`PiiAnalyzer`."""

    program_name: str | None
    classified_fields: list[PiiClassification] = field(default_factory=list)
    exposures: list[PiiExposure] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        by_category: dict[str, int] = {}
        for item in self.classified_fields:
            by_category[item.category.value] = (
                by_category.get(item.category.value, 0) + 1
            )
        return {
            "program_name": self.program_name,
            "classified_fields": [item.to_dict() for item in self.classified_fields],
            "exposures": [exp.to_dict() for exp in self.exposures],
            "summary": {
                "classified_count": len(self.classified_fields),
                "exposure_count": len(self.exposures),
                "by_category": by_category,
            },
            "caveats": list(self.caveats),
        }


def _name_tokens(name: str) -> list[str]:
    cleaned = name.upper().replace("_", "-")
    return [tok for tok in cleaned.split("-") if tok]


_TRAILING_DIGITS = re.compile(r"(?<=[A-Z])\d+$")


def _matches_rule(tokens: list[str], rule: _Rule) -> bool:
    # EMAIL1, PHONE2: a number glued on still names the same thing
    token_set = set(tokens) | {_TRAILING_DIGITS.sub("", tok) for tok in tokens}
    if token_set & rule.exact_tokens:
        return True
    for first, second in rule.pair_tokens:
        if first in token_set and second in token_set:
            return True
    return False


def _pic_width(picture: str | None, size: int | None) -> int | None:
    if size is not None:
        return size
    if not picture:
        return None
    total = 0
    i = 0
    upper = picture.upper()
    while i < len(upper):
        ch = upper[i]
        if ch in "9XANB0Z*$+-.,/":
            if i + 1 < len(upper) and upper[i + 1] == "(":
                close = upper.find(")", i + 2)
                if close != -1 and upper[i + 2 : close].isdigit():
                    total += int(upper[i + 2 : close])
                    i = close + 1
                    continue
            total += 1
        i += 1
    return total if total > 0 else None


_ALLOWED_CODE_PREFIXES: frozenset[str] = frozenset({"POSTAL", "ZIP", "CVV", "CVC"})
_SUBSCRIPT_RE = re.compile(r"\([^)]*\)")
_QUAL_SPLIT_RE = re.compile(r"\s+(?:OF|IN)\s+")


def classify_field(
    name: str,
    *,
    picture: str | None = None,
    size: int | None = None,
) -> tuple[PiiCategory, str, str] | None:
    """Classify a COBOL data-item name and optional PIC/width as PII.

    Returns ``(category, confidence, reason)`` or ``None`` if the field is not
    recognized as sensitive or looks like a flag/counter/metadata field.
    """
    tokens = _name_tokens(name)
    if not tokens or tokens[0] == "FILLER":
        return None
    if tokens[-1] in _NON_PII_SUFFIXES and not (
        tokens[-1] in ("CODE", "CD")
        and len(tokens) >= 2
        and tokens[-2] in _ALLOWED_CODE_PREFIXES
    ):
        return None
    width = _pic_width(picture, size)
    for rule in _RULES:
        if not _matches_rule(tokens, rule):
            continue
        if width is not None and width < rule.min_size:
            if not (
                rule.category is PiiCategory.PAYMENT_CARD
                and {"CVV", "CVC"} & set(tokens)
            ):
                continue
        return (rule.category, rule.confidence, rule.reason)
    if tokens[-1] == "CARD" and width is not None and 12 <= width <= 19:
        # CUST-CARD X(16): a field named for the card, as wide as a number
        return (PiiCategory.PAYMENT_CARD, "medium", "card field name and width")
    return None


def classify_in_group(
    name: str,
    ancestors: Iterable[str],
    *,
    picture: str | None = None,
    size: int | None = None,
) -> tuple[PiiCategory, str, str] | None:
    """:func:`classify_field`, and when *name* alone says nothing, the
    nearest of its *ancestors* (group names, outermost first) that names
    PII: ``SSN-AREA 9(3)`` under ``05 CUST-SSN`` is part of the SSN, as
    ``FIRST X(10)`` under ``05 CUST-NAME`` is part of a name. A part named
    as metadata (``SSN-FLAG``) or FILLER (the dashes) stays unclassified."""
    hit = classify_field(name, picture=picture, size=size)
    if hit is not None:
        return hit
    tokens = _name_tokens(name)
    if not tokens or tokens[0] == "FILLER" or tokens[-1] in _NON_PII_SUFFIXES:
        return None
    for ancestor in reversed(list(ancestors)):
        group = classify_field(ancestor)
        if group is not None:
            return (group[0], group[1], f"part of {ancestor}: {group[2]}")
    return None


def _item_picture(item: CobolDataItem) -> str | None:
    pic = getattr(item, "picture_clause", None)
    if pic is None:
        return None
    raw = (
        getattr(pic, "pattern", None)
        or getattr(pic, "raw_picture", None)
        or getattr(pic, "picture_string", None)
    )
    return str(raw) if raw else None


@dataclass
class _PiiIndex:
    classified: list[PiiClassification] = field(default_factory=list)
    by_name: dict[str, list[PiiClassification]] = field(default_factory=dict)
    group_paths: dict[tuple[str, ...], list[PiiClassification]] = field(
        default_factory=dict
    )
    groups_by_name: dict[str, list[tuple[str, ...]]] = field(default_factory=dict)


@dataclass
class _RootSpans:
    """Byte-offset spans belonging to one shared storage area (01 root or FD)."""

    pii: list[tuple[int, int, PiiClassification]] = field(default_factory=list)
    pii_all: list[PiiClassification] = field(default_factory=list)
    items: list[tuple[tuple[str, ...], int, int]] = field(default_factory=list)
    unknown_roots: list[tuple[str, ...]] = field(default_factory=list)


def _storage_root_key(
    record: CobolDataItem,
    siblings_by_name: dict[str, CobolDataItem],
    section_name: str,
) -> str:
    """Canonical storage-area key shared by FD implicit redefinitions and REDEFINES."""
    if section_name == "FILE":
        fd_name = record.get_metadata("fd_file_name")
        if fd_name:
            return f"FD:{str(fd_name).upper()}"
    current = record
    visited: set[int] = {id(current)}
    while current.redefines:
        target = siblings_by_name.get(current.redefines.upper())
        if target is None or id(target) in visited:
            break
        visited.add(id(target))
        current = target
    return f"REC:{id(current)}"


def _register_alias_path(
    index: _PiiIndex,
    path: tuple[str, ...],
    entries: list[PiiClassification],
) -> None:
    """Register *path* in *index* as exposing every PII item in *entries*."""
    bucket = index.group_paths.get(path)
    if bucket is None:
        bucket = []
        index.group_paths[path] = bucket
        index.groups_by_name.setdefault(path[-1], []).append(path)
    existing = {entry.qualified_name for entry in bucket}
    for entry in entries:
        if entry.qualified_name not in existing:
            bucket.append(entry)
            existing.add(entry.qualified_name)


def _collect_record_spans(
    record: CobolDataItem,
    bucket: _RootSpans,
    classified_by_path: dict[tuple[str, ...], PiiClassification],
) -> list[dict[str, Any]]:
    """Lay out *record*, recording PII and non-PII byte spans into *bucket*."""
    record_layout = compute_record_layout(record)
    for item in record_layout:
        if item.level == 88 or item.name.upper() == "FILLER":
            continue
        path = tuple(part.upper() for part in item.qualified_name.split("."))
        classified = classified_by_path.get(path)
        if classified is not None:
            bucket.pii_all.append(classified)
        if (
            item.byte_offset is not None
            and item.byte_length is not None
            and item.byte_length > 0
        ):
            start = item.byte_offset
            end = start + item.byte_length
            if classified is not None:
                bucket.pii.append((start, end, classified))
            else:
                bucket.items.append((path, start, end))
        elif item.level == 1 and classified is None:
            bucket.unknown_roots.append(path)
    return [item.to_dict() for item in record_layout]


def _collect_renames_spans(
    section: Any,
    placed: list[tuple[CobolDataItem, list[dict[str, Any]]]],
    record_roots: dict[str, str],
    roots: dict[str, _RootSpans],
) -> None:
    """Record level-66 RENAMES byte spans under their owning storage root."""
    for node in getattr(section, "children", ()):
        if not isinstance(node, RenamesItem):
            continue
        entry = renames_layout(node, placed)
        if entry is None:
            continue
        root_name = str(entry.get("parent_qualified_name") or "").upper()
        root_key = record_roots.get(root_name)
        start = entry.get("byte_offset")
        length = entry.get("byte_length")
        if root_key is None or start is None or not length:
            continue
        path = tuple(part.upper() for part in str(entry["qualified_name"]).split("."))
        roots[root_key].items.append((path, int(start), int(start) + int(length)))


def _index_section_aliases(
    section: Any,
    section_name: str,
    classified_by_path: dict[tuple[str, ...], PiiClassification],
    index: _PiiIndex,
) -> None:
    """Index REDEFINES, FD implicit multiple-01 redefinitions, and level-66 RENAMES."""
    records = [
        r for r in getattr(section, "data_items", ()) if isinstance(r, CobolDataItem)
    ]
    if not records:
        return
    siblings_by_name = {(r.name or "").upper(): r for r in records if r.name}
    roots: dict[str, _RootSpans] = {}
    record_roots: dict[str, str] = {}
    placed: list[tuple[CobolDataItem, list[dict[str, Any]]]] = []
    for record in records:
        root_key = _storage_root_key(record, siblings_by_name, section_name)
        if record.name:
            record_roots[record.name.upper()] = root_key
        bucket = roots.setdefault(root_key, _RootSpans())
        record_dicts = _collect_record_spans(record, bucket, classified_by_path)
        placed.append((record, record_dicts))

    _collect_renames_spans(section, placed, record_roots, roots)

    for bucket in roots.values():
        if not bucket.pii_all:
            continue
        for path, start, end in bucket.items:
            overlapped = [
                entry
                for p_start, p_end, entry in bucket.pii
                if start < p_end and p_start < end
            ]
            if overlapped:
                _register_alias_path(index, path, overlapped)
        for path in bucket.unknown_roots:
            _register_alias_path(index, path, bucket.pii_all)


def _collect_pii_items(ast: CobolProgram) -> _PiiIndex:
    """Walk DATA DIVISION items and return classifications plus lookup maps.

    Also maps group paths, bare group names, and storage aliases (REDEFINES,
    FILE SECTION multiple-01 implicit redefinitions, and level-66 RENAMES) to
    overlapping classified elementary items so ``WRITE CUSTOMER-REC``, aliased
    outputs, and qualified ``OF``/``IN`` operands resolve accurately.
    """
    index = _PiiIndex()
    data_div = ast.get_division("DATA")
    if data_div is None:
        return index

    def walk(
        item: CobolDataItem,
        ancestors: list[str],
        section_classified: dict[tuple[str, ...], PiiClassification],
    ) -> None:
        name = (item.name or "").upper()
        if not name or item.level == 88:
            return
        path = [*ancestors, name]
        children = [
            c for c in item.children if isinstance(c, CobolDataItem) and c.level != 88
        ]
        if not children:
            pic = _item_picture(item)
            hit = classify_in_group(name, ancestors, picture=pic)
            if hit is not None:
                cat, conf, reason = hit
                entry = PiiClassification(
                    field_name=name,
                    qualified_name=".".join(path),
                    category=cat,
                    confidence=conf,
                    reason=reason,
                    picture=pic,
                    usage=getattr(item, "usage", None),
                    line=item.location.line if item.location else 0,
                )
                index.classified.append(entry)
                index.by_name.setdefault(name, []).append(entry)
                section_classified[tuple(path)] = entry
                for depth in range(1, len(ancestors) + 1):
                    _register_alias_path(index, tuple(ancestors[:depth]), [entry])
            return
        for child in children:
            walk(child, path, section_classified)

    for sec_key, section in getattr(data_div, "_sections", {}).items():
        section_classified: dict[tuple[str, ...], PiiClassification] = {}
        for root_item in getattr(section, "data_items", ()):
            if isinstance(root_item, CobolDataItem):
                walk(root_item, [], section_classified)
        if section_classified:
            section_name = str(
                getattr(section, "section_name", None) or sec_key
            ).upper()
            _index_section_aliases(section, section_name, section_classified, index)
    return index


def _statement_operands(stmt: Any) -> list[str]:
    names: list[str] = []
    if isinstance(stmt, DisplayStatement):
        for op in getattr(stmt, "items", ()) or getattr(stmt, "operands", ()):
            text = str(op).strip()
            if text and not (text.startswith(("'", '"'))):
                names.append(text.upper())
    elif isinstance(stmt, (IOWriteStatement, IORewriteStatement)):
        for attr in ("record_name", "from_clause"):
            val = getattr(stmt, attr, None)
            if val:
                names.append(str(val).upper())
    elif isinstance(stmt, ExecCicsStatement):
        cmd = str(stmt.cics_command or "").upper()
        if cmd in _CICS_OUTPUT_COMMANDS:
            lit_opts = stmt.literal_options
            for opt_name, val in (stmt.options or {}).items():
                if opt_name in lit_opts:
                    continue
                if isinstance(val, str) and val and not val.startswith(("'", '"')):
                    names.append(val.upper())
    return names


def _sink_info(stmt: Any) -> tuple[str, str]:
    if isinstance(stmt, DisplayStatement):
        return ("DISPLAY", "WARNING")
    if isinstance(stmt, IOWriteStatement):
        return ("WRITE", "INFO")
    if isinstance(stmt, IORewriteStatement):
        return ("REWRITE", "INFO")
    if isinstance(stmt, ExecCicsStatement):
        cmd = str(stmt.cics_command or "CICS").upper()
        return (f"EXEC CICS {cmd}", "WARNING")
    return ("OUTPUT", "INFO")


def _ancestors_match(ancestors: tuple[str, ...], qualifiers: list[str]) -> bool:
    """True when *qualifiers* (innermost-first) appear as a subsequence of *ancestors*."""
    pos = len(ancestors) - 1
    for qual in qualifiers:
        while pos >= 0 and ancestors[pos] != qual:
            pos -= 1
        if pos < 0:
            return False
        pos -= 1
    return True


def _resolve_qualified(
    target: str,
    qualifiers: list[str],
    index: _PiiIndex,
    raw_name: str,
    line: int,
    caveats: list[str],
) -> list[PiiClassification]:
    item_matches = [
        entry
        for entry in index.by_name.get(target, ())
        if _ancestors_match(tuple(entry.qualified_name.split(".")[:-1]), qualifiers)
    ]
    if len(item_matches) == 1:
        return item_matches
    if len(item_matches) > 1:
        caveats.append(
            f"Qualified operand '{raw_name}' (line {line}) matched {len(item_matches)} "
            "classified items; exposure skipped rather than guessing"
        )
        return []
    group_matches = [
        grp_path
        for grp_path in index.groups_by_name.get(target, ())
        if _ancestors_match(grp_path[:-1], qualifiers)
    ]
    if len(group_matches) == 1:
        return list(index.group_paths[group_matches[0]])
    if len(group_matches) > 1:
        caveats.append(
            f"Qualified group operand '{raw_name}' (line {line}) matched "
            f"{len(group_matches)} groups; exposure skipped rather than guessing"
        )
        return []
    if target in index.by_name or target in index.groups_by_name:
        caveats.append(
            f"Qualified operand '{raw_name}' (line {line}) did not match any "
            "declared qualifier chain; exposure skipped rather than falling back to bare name"
        )
    return []


def _resolve_operand(
    raw_name: str,
    line: int,
    index: _PiiIndex,
    caveats: list[str],
) -> list[PiiClassification]:
    cleaned = _SUBSCRIPT_RE.sub("", raw_name).strip()
    parts = [p.strip() for p in _QUAL_SPLIT_RE.split(cleaned) if p.strip()]
    if not parts:
        return []
    target = parts[0]
    qualifiers = parts[1:]
    if qualifiers:
        return _resolve_qualified(target, qualifiers, index, raw_name, line, caveats)
    if target in index.by_name:
        matches = index.by_name[target]
        if len(matches) == 1:
            return list(matches)
        caveats.append(
            f"Unqualified operand '{raw_name}' (line {line}) matched {len(matches)} "
            "classified items; exposure skipped rather than guessing"
        )
        return []
    if target in index.groups_by_name:
        groups = index.groups_by_name[target]
        if len(groups) == 1:
            return list(index.group_paths[groups[0]])
        caveats.append(
            f"Unqualified group operand '{raw_name}' (line {line}) matched "
            f"{len(groups)} groups; exposure skipped rather than guessing"
        )
        return []
    return []


def _exposures_for_statement(
    stmt: Any,
    paragraph: str | None,
    index: _PiiIndex,
    caveats: list[str],
) -> list[PiiExposure]:
    sink, base_severity = _sink_info(stmt)
    line = stmt.location.line if getattr(stmt, "location", None) else 0
    seen: set[tuple[str, str]] = set()
    exposures: list[PiiExposure] = []
    for raw_name in _statement_operands(stmt):
        for hit in _resolve_operand(raw_name, line, index, caveats):
            key = (hit.qualified_name, sink)
            if key in seen:
                continue
            seen.add(key)
            sev = (
                "WARNING"
                if hit.category
                in (PiiCategory.SSN, PiiCategory.PAYMENT_CARD, PiiCategory.CREDENTIAL)
                or base_severity == "WARNING"
                else "INFO"
            )
            display_name = hit.qualified_name or hit.field_name
            exposures.append(
                PiiExposure(
                    field_name=hit.field_name,
                    qualified_name=hit.qualified_name,
                    category=hit.category,
                    sink=sink,
                    severity=sev,
                    message=(
                        f"PII field {display_name} ({hit.category.value}) "
                        f"output via {sink} without masking"
                    ),
                    line=line,
                    paragraph=paragraph,
                    location=getattr(stmt, "location", None),
                )
            )
    return exposures


def _iter_unit_statements(ast: CobolProgram) -> Iterable[tuple[str | None, Any]]:
    procedure = ast.get_division("PROCEDURE")
    if procedure is None:
        return
    for para in getattr(procedure, "paragraphs", ()):
        for stmt in para.statements:
            yield para.paragraph_name, stmt
    for section in getattr(procedure, "_sections", {}).values():
        for para in getattr(section, "paragraphs", ()):
            for stmt in para.statements:
                yield para.paragraph_name, stmt


_SINK_TYPES = (
    DisplayStatement,
    IOWriteStatement,
    IORewriteStatement,
    ExecCicsStatement,
)


def _scan_exposures(
    program: CobolProgram,
    index: _PiiIndex,
    caveats: list[str],
) -> list[PiiExposure]:
    exposures: list[PiiExposure] = []
    seen_stmts: set[int] = set()
    for para_name, stmt in _iter_unit_statements(program):
        for sub in stmt.traverse_depth_first():
            if id(sub) in seen_stmts or not isinstance(sub, _SINK_TYPES):
                continue
            seen_stmts.add(id(sub))
            exposures.extend(_exposures_for_statement(sub, para_name, index, caveats))
    for sub in own_statements(program):
        if id(sub) in seen_stmts or not isinstance(sub, _SINK_TYPES):
            continue
        seen_stmts.add(id(sub))
        exposures.extend(_exposures_for_statement(sub, None, index, caveats))
    exposures.sort(key=lambda e: (e.line, e.field_name, e.sink))
    return exposures


class PiiAnalyzer:
    """Classify sensitive/PII data items and detect unmasked outputs."""

    def analyze(self, ast: CobolProgram | ProgramContext) -> PiiReport:
        program = ast.ast if isinstance(ast, ProgramContext) else ast
        index = _collect_pii_items(program)
        caveats = list(input_caveats(program))
        exposures = _scan_exposures(program, index, caveats) if index.by_name else []
        return PiiReport(
            program_name=program.program_name,
            classified_fields=index.classified,
            exposures=exposures,
            caveats=caveats,
        )
