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

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from ..models.ast_base import SourceLocation
from ..models.data_items import CobolDataItem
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
        exact_tokens=frozenset({"SSN", "SSNO", "SSNUM", "SOCSEC", "SIN", "TIN"}),
        pair_tokens=(
            ("SOC", "SEC"),
            ("SOCIAL", "SEC"),
            ("SOCIAL", "SECURITY"),
            ("TAX", "ID"),
            ("TAXPAYER", "ID"),
        ),
        min_size=9,
        confidence="high",
        reason="tax/social-security identifier name and width",
    ),
    _Rule(
        category=PiiCategory.PAYMENT_CARD,
        exact_tokens=frozenset(
            {"PAN", "CARDNUM", "CARDNO", "CCNUM", "CCNO", "CVV", "CVC"}
        ),
        pair_tokens=(
            ("CARD", "NUM"),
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
        ),
        min_size=6,
        confidence="high",
        reason="date-of-birth field name",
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
            {"PHONE", "PHONENO", "PHONENUM", "TELNO", "MOBILE", "CELLPHONE"}
        ),
        pair_tokens=(
            ("PHONE", "NUM"),
            ("PHONE", "NO"),
            ("TEL", "NUM"),
            ("TEL", "NO"),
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
        exact_tokens=frozenset({"PASSPORT", "DRIVLIC", "DLNUM", "NATID"}),
        pair_tokens=(
            ("PASSPORT", "NUM"),
            ("PASSPORT", "NO"),
            ("DRIVER", "LIC"),
            ("DRIVERS", "LIC"),
            ("NATIONAL", "ID"),
            ("GOV", "ID"),
        ),
        min_size=6,
        confidence="high",
        reason="government identifier field name",
    ),
    _Rule(
        category=PiiCategory.SALARY,
        exact_tokens=frozenset(
            {"SALARY", "WAGE", "WAGES", "COMPENSATION", "PAYRATE", "INCOME"}
        ),
        pair_tokens=(
            ("ANNUAL", "SAL"),
            ("BASE", "SAL"),
            ("GROSS", "PAY"),
            ("NET", "PAY"),
            ("PAY", "RATE"),
            ("EMP", "SAL"),
        ),
        min_size=3,
        confidence="medium",
        reason="salary / compensation field name",
    ),
    _Rule(
        category=PiiCategory.PERSON_NAME,
        exact_tokens=frozenset(
            {"SURNAME", "FIRSTNAME", "LASTNAME", "FULLNAME", "MIDNAME"}
        ),
        pair_tokens=(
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
            ("PERSON", "NAME"),
            ("CLIENT", "NAME"),
            ("F", "NAME"),
            ("L", "NAME"),
        ),
        min_size=4,
        confidence="medium",
        reason="personal name field",
    ),
    _Rule(
        category=PiiCategory.ADDRESS,
        exact_tokens=frozenset(
            {"STREET", "ZIPCODE", "POSTAL", "POSTCODE", "ADDR1", "ADDR2"}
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

    def to_dict(self) -> dict[str, Any]:
        return {
            "field_name": self.field_name,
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


def _matches_rule(tokens: list[str], rule: _Rule) -> bool:
    token_set = set(tokens)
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
    if tokens[-1] in _NON_PII_SUFFIXES:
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
    return None


def _item_picture(item: CobolDataItem) -> str | None:
    pic = getattr(item, "picture_clause", None)
    if pic is None:
        return None
    raw = getattr(pic, "raw_picture", None) or getattr(pic, "picture_string", None)
    return str(raw) if raw else None


def _collect_pii_items(
    ast: CobolProgram,
) -> tuple[
    list[PiiClassification],
    dict[str, PiiClassification],
    dict[str, list[PiiClassification]],
]:
    """Walk DATA DIVISION items and return classifications plus lookup maps.

    Also maps group ancestors to the classified elementary items inside them so
    ``WRITE CUSTOMER-REC`` flags PII contained in ``CUSTOMER-REC``.
    """
    classified: list[PiiClassification] = []
    by_name: dict[str, PiiClassification] = {}
    group_members: dict[str, list[PiiClassification]] = {}

    data_div = ast.get_division("DATA")
    if data_div is None:
        return classified, by_name, group_members

    def walk(item: CobolDataItem, ancestors: list[str]) -> None:
        name = (item.name or "").upper()
        if not name or item.level == 88:
            return
        path = [*ancestors, name]
        children = [
            c for c in item.children if isinstance(c, CobolDataItem) and c.level != 88
        ]
        if not children:
            pic = _item_picture(item)
            hit = classify_field(name, picture=pic)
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
                classified.append(entry)
                by_name.setdefault(name, entry)
                for anc in ancestors:
                    group_members.setdefault(anc, []).append(entry)
            return
        for child in children:
            walk(child, path)

    for section in getattr(data_div, "_sections", {}).values():
        for root_item in getattr(section, "data_items", ()):
            if isinstance(root_item, CobolDataItem):
                walk(root_item, [])
    return classified, by_name, group_members


def _statement_operands(stmt: Any) -> list[str]:
    names: list[str] = []
    if isinstance(stmt, DisplayStatement):
        for op in getattr(stmt, "items", ()) or getattr(stmt, "operands", ()):
            text = str(op).strip()
            if text and not (text.startswith(("'", '"'))):
                names.append(text.upper())
    elif isinstance(stmt, (IOWriteStatement, IORewriteStatement)):
        for attr in ("record_name", "from_identifier"):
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


def _exposures_for_statement(
    stmt: Any,
    paragraph: str | None,
    by_name: dict[str, PiiClassification],
    group_members: dict[str, list[PiiClassification]],
) -> list[PiiExposure]:
    sink, base_severity = _sink_info(stmt)
    line = stmt.location.line if getattr(stmt, "location", None) else 0
    seen: set[tuple[str, str]] = set()
    exposures: list[PiiExposure] = []
    for raw_name in _statement_operands(stmt):
        base = raw_name.split("(")[0].strip()
        hits: list[PiiClassification] = []
        if base in by_name:
            hits.append(by_name[base])
        elif base in group_members:
            hits.extend(group_members[base])
        for hit in hits:
            key = (hit.field_name, sink)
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
            exposures.append(
                PiiExposure(
                    field_name=hit.field_name,
                    category=hit.category,
                    sink=sink,
                    severity=sev,
                    message=(
                        f"PII field {hit.field_name} ({hit.category.value}) "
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
    by_name: dict[str, PiiClassification],
    group_members: dict[str, list[PiiClassification]],
) -> list[PiiExposure]:
    exposures: list[PiiExposure] = []
    seen_stmts: set[int] = set()
    for para_name, stmt in _iter_unit_statements(program):
        for sub in stmt.traverse_depth_first():
            if id(sub) in seen_stmts or not isinstance(sub, _SINK_TYPES):
                continue
            seen_stmts.add(id(sub))
            exposures.extend(
                _exposures_for_statement(sub, para_name, by_name, group_members)
            )
    for sub in own_statements(program):
        if id(sub) in seen_stmts or not isinstance(sub, _SINK_TYPES):
            continue
        seen_stmts.add(id(sub))
        exposures.extend(_exposures_for_statement(sub, None, by_name, group_members))
    exposures.sort(key=lambda e: (e.line, e.field_name, e.sink))
    return exposures


class PiiAnalyzer:
    """Classify sensitive/PII data items and detect unmasked outputs."""

    def analyze(self, ast: CobolProgram | ProgramContext) -> PiiReport:
        program = ast.ast if isinstance(ast, ProgramContext) else ast
        classified, by_name, group_members = _collect_pii_items(program)
        exposures = _scan_exposures(program, by_name, group_members) if by_name else []
        caveats = input_caveats(program)
        return PiiReport(
            program_name=program.program_name,
            classified_fields=classified,
            exposures=exposures,
            caveats=caveats,
        )
