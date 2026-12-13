"""
Language Environment (LE) function and service analyzer.

Detects two categories of IBM Language Environment usage in COBOL programs:

1. **COBOL intrinsic functions** – expressions of the form
   ``FUNCTION <name>(<args>)`` (e.g. ``FUNCTION LENGTH(WS-VAR)``,
   ``FUNCTION UPPER-CASE(WS-NAME)``).

2. **IBM LE callable services** – ``CALL "CEExxxx"`` statements that invoke
   IBM Language Environment runtime services such as ``CEEDATM``,
   ``CEEGMT``, ``CEEGTST``, ``CEEHDLR``, etc.  Dynamic calls whose
   ``possible_values`` (populated by :class:`~lucille.cobol.analysis.
   value_tracker.DynamicCallAnalyzer`) contain a CEE-prefixed name are also
   reported.

The analyzer works entirely on the already-parsed AST – no re-tokenization is
required.  Intrinsic function references are found by scanning every
statement's text fields (operands, expression strings, source fields) with a
regex that recognises both ``FUNCTION LENGTH`` (space-separated, as stored by
the COMPUTE parser) and ``FUNCTIONLENGTH`` (concatenated, as stored by the
MOVE parser).

All function-name and service-name constants are sourced from
:class:`~lucille.cobol.dialects.ibm_enterprise.IBMEnterpriseCobol` so that the
dialect module remains the single source of truth.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..dialects.ibm_enterprise import IBMEnterpriseCobol
from ..models.statements.base import ClauseAttr
from ..models.walk import own_statements
from .caveats import call_caveats, input_caveats, merge_caveats

if TYPE_CHECKING:
    from ..models.program import CobolProgram
    from ..models.statements.base import CobolStatement

# Matches FUNCTION followed immediately or with spaces by an identifier name.
# Handles both concatenated form (MOVE parser) and space-separated form
# (COMPUTE parser).
#
# FUNCTION must be a word of its own: a data name that merely contains it
# (WS-FUNCTIONAL, DLI-FUNCTIONS, FUNCTIONAL-CODE) is not a function
# reference, and used to be reported as intrinsic "AL", "S", "AL-CODE".
# The no-space form is accepted only for a known intrinsic name (see
# `_check_intrinsic_functions`), which is what tells FUNCTIONLENGTH from
# FUNCTIONAL-CODE.
_FUNCTION_RE = re.compile(
    r"(?<![A-Z0-9-])FUNCTION(\s*)([A-Z][A-Z0-9-]*)",
    re.IGNORECASE,
)

# A quoted literal embedded in a longer text (``A = 'FUNCTION LENGTH(B)'``),
# with COBOL's doubled-quote escape. Whole-literal texts are skipped by
# ``_add``; a WHEN condition's text carries its literals inline (#506).
_EMBEDDED_LITERAL_RE = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"")

# Single source of truth: reference the dialect class attributes directly.
_IBM_INTRINSIC_FUNCTIONS: frozenset[str] = frozenset(
    IBMEnterpriseCobol.IBM_INTRINSIC_FUNCTIONS
)
_IBM_LE_SERVICES: frozenset[str] = frozenset(
    IBMEnterpriseCobol.IBM_LE_CALLABLE_SERVICES
)
_LE_SERVICE_CATEGORY: dict[str, str] = dict(
    IBMEnterpriseCobol.IBM_LE_SERVICE_CATEGORIES
)


@dataclass
class LEFunctionUsage:
    """A single intrinsic FUNCTION reference found in a COBOL statement.

    Attributes:
        function_name:  Upper-cased name of the intrinsic function
                        (e.g. ``"LENGTH"``, ``"UPPER-CASE"``).
        is_ibm_function: True when the name is in IBM Enterprise COBOL's
                         intrinsic-function set.
        statement_type: Statement verb in which the reference appeared
                        (e.g. ``"MOVE"``, ``"COMPUTE"``).
        context_text:   The operand / expression text where the match was
                        found (may be ``None`` when not available).
        location:       Source location of the containing statement, or
                        ``None`` when unavailable.
    """

    function_name: str
    is_ibm_function: bool
    statement_type: str
    context_text: str | None = None
    location: object = None  # SourceLocation or None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict."""
        return {
            "function_name": self.function_name,
            "is_ibm_function": self.is_ibm_function,
            "statement_type": self.statement_type,
            "context_text": self.context_text,
            "location": (
                self.location.to_dict()
                if self.location and hasattr(self.location, "to_dict")
                else None
            ),
        }


@dataclass
class LEServiceCall:
    """A CALL statement that targets an IBM LE callable service.

    Attributes:
        service_name:  Upper-cased CEE service name (e.g. ``"CEEDATM"``).
        is_known_service: True when the name is in the known LE service set.
        is_dynamic:    True when the called name came from a variable rather
                       than a string literal.
        using_params:  List of parameter names from the USING clause.
        location:      Source location of the CALL statement, or ``None``.
        category:      Service category derived from the IBM LE service
                       catalogue (e.g. ``"datetime"``, ``"storage"``), or
                       ``"unknown"`` for unrecognised services.
    """

    service_name: str
    is_known_service: bool
    is_dynamic: bool
    using_params: list[str] = field(default_factory=list)
    location: object = None  # SourceLocation or None
    category: str = "unknown"

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict."""
        return {
            "service_name": self.service_name,
            "is_known_service": self.is_known_service,
            "is_dynamic": self.is_dynamic,
            "using_params": self.using_params,
            "category": self.category,
            "location": (
                self.location.to_dict()
                if self.location and hasattr(self.location, "to_dict")
                else None
            ),
        }


@dataclass
class LEAnalysisResult:
    """Full Language Environment analysis result for a COBOL program.

    Attributes:
        intrinsic_usages:  All FUNCTION references found.
        le_service_calls:  All CALL statements to IBM LE services.
    """

    intrinsic_usages: list[LEFunctionUsage] = field(default_factory=list)
    le_service_calls: list[LEServiceCall] = field(default_factory=list)
    #: What the analysis could not see (see :mod:`.caveats`): a dynamic
    #: CALL no analysis resolved may name an LE service.
    caveats: list[str] = field(default_factory=list)

    @property
    def uses_intrinsic_functions(self) -> bool:
        """True if any FUNCTION reference was found."""
        return bool(self.intrinsic_usages)

    @property
    def uses_language_environment(self) -> bool:
        """True if any IBM LE callable service was found."""
        return bool(self.le_service_calls)

    @property
    def unique_functions(self) -> list[str]:
        """Sorted list of unique intrinsic function names used."""
        return sorted({u.function_name for u in self.intrinsic_usages})

    @property
    def unique_services(self) -> list[str]:
        """Sorted list of unique LE service names called."""
        return sorted({c.service_name for c in self.le_service_calls})

    @property
    def service_categories(self) -> set[str]:
        """Set of LE service categories present in the program."""
        return {c.category for c in self.le_service_calls}

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable summary dict."""
        return {
            "uses_intrinsic_functions": self.uses_intrinsic_functions,
            "uses_language_environment": self.uses_language_environment,
            "unique_functions": self.unique_functions,
            "unique_services": self.unique_services,
            "service_categories": sorted(self.service_categories),
            "intrinsic_usages": [u.to_dict() for u in self.intrinsic_usages],
            "le_service_calls": [c.to_dict() for c in self.le_service_calls],
            "caveats": list(self.caveats),
        }


# ── Helper functions ───────────────────────────────────────────────────────────


def _is_le_service(name: str) -> bool:
    """Return True if *name* is a known IBM LE callable service."""
    return name.upper() in _IBM_LE_SERVICES


def _is_cee_prefixed(name: str) -> bool:
    """Return True if *name* starts with the CEE prefix (case-insensitive)."""
    return name.upper().startswith("CEE")


def _strip_embedded_literals(text: str | None) -> str | None:
    """Replace embedded quoted literals with empty quotes so prose is not scanned."""
    if not isinstance(text, str):
        return None
    return _EMBEDDED_LITERAL_RE.sub("''", text)


class _FieldCollector:
    """De-duplicated collector of text fragments that may contain FUNCTION refs."""

    def __init__(self) -> None:
        self._seen: set[str] = set()
        self.fields: list[str] = []

    def add(self, text: str | None) -> None:
        if not text or text in self._seen:
            return
        # A quoted string literal can never contain a real intrinsic-function
        # reference — DISPLAY 'FUNCTION KEYS ARE DISABLED' is prose, not a
        # FUNCTION call — so scanning it only manufactures false positives.
        if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
            return
        self._seen.add(text)
        self.fields.append(text)

    def add_unquoted(self, text: str | None) -> None:
        self.add(_strip_embedded_literals(text))


def _collect_operands(stmt: CobolStatement, collector: _FieldCollector) -> None:
    """Collect base operands, rejoining split ``FUNCTION`` + call pairs."""
    # Base operands list present on every statement. Some parsers (STRING)
    # split `FUNCTION UPPER-CASE(X)` into a bare "FUNCTION" operand and the
    # call that follows it; rejoin the pair so the reference is not lost.
    operands = list(stmt.operands)
    for index, op in enumerate(operands):
        if (
            isinstance(op, str)
            and op.strip().upper() == "FUNCTION"
            and index + 1 < len(operands)
        ):
            collector.add(f"FUNCTION {operands[index + 1]}")
        else:
            collector.add(op)


def _collect_condition(node: object, collector: _FieldCollector) -> None:
    """Collect text from IF / PERFORM UNTIL condition trees."""
    raw = getattr(node, "operands", None)
    if isinstance(raw, list) and raw:
        # The whole condition's text (PERFORM UNTIL); its tree below
        # repeats the same operands, so stop here.
        for text in raw:
            if isinstance(text, str):
                collector.add_unquoted(text)
        return
    for attr in ("left_operand", "right_operand"):
        value = getattr(node, attr, None)
        if isinstance(value, str):
            collector.add_unquoted(value)
    for child in getattr(node, "children", None) or []:
        _collect_condition(child, collector)


_WHEN_SELECTOR_KEYS: tuple[tuple[str, str | None], ...] = (
    ("text", None),
    ("value", "quoted"),
    ("start", "start_quoted"),
    ("end", "end_quoted"),
)


def _collect_when_selector(selector: object, collector: _FieldCollector) -> None:
    if not isinstance(selector, dict):
        return
    for key, quoted_key in _WHEN_SELECTOR_KEYS:
        value = selector.get(key)
        if isinstance(value, str) and not (quoted_key and selector.get(quoted_key)):
            collector.add_unquoted(value)


def _collect_when_clauses(stmt: CobolStatement, collector: _FieldCollector) -> None:
    """Collect EVALUATE WHEN selectors and SEARCH WHEN conditions (#506)."""
    # An EVALUATE arm is a WhenClause node with ``selectors`` dicts; a SEARCH
    # arm is a plain dict with its ``condition`` text. A quoted selector
    # literal is prose (its quotes are stripped, so the flag is the only tell);
    # a literal inside a condition's text keeps its quotes and is blanked out,
    # so ``WHEN A = 'FUNCTION LENGTH(B)'`` names no function.
    for clause in getattr(stmt, ClauseAttr.WHEN_CLAUSES, None) or []:
        if isinstance(clause, dict):
            condition_text = clause.get("condition")
            if isinstance(condition_text, str):
                collector.add_unquoted(condition_text)
            continue
        for selector in getattr(clause, "selectors", None) or []:
            _collect_when_selector(selector, collector)


_INSPECT_CLAUSE_KEYS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("tallying_clauses", ("value", "before", "after")),
    ("replacing_clauses", ("from_value", "to_value", "before", "after")),
)
_INSPECT_CONVERTING_ATTRS: tuple[str, ...] = (
    "converting_from",
    "converting_to",
    "converting_before",
    "converting_after",
)


def _collect_inspect_fields(stmt: CobolStatement, collector: _FieldCollector) -> None:
    """Collect INSPECT TALLYING / REPLACING / CONVERTING operands (#506)."""
    for attr, keys in _INSPECT_CLAUSE_KEYS:
        for inspect_clause in getattr(stmt, attr, None) or []:
            if not isinstance(inspect_clause, dict):
                continue
            for key in keys:
                value = inspect_clause.get(key)
                if isinstance(value, str):
                    collector.add(value)
    for attr in _INSPECT_CONVERTING_ATTRS:
        value = getattr(stmt, attr, None)
        if isinstance(value, str):
            collector.add(value)


def _collect_text_fields(stmt: CobolStatement) -> list[str]:
    """Collect all text fields from a statement that may contain FUNCTION refs.

    Returns a list of (non-empty, non-duplicate) strings to scan for
    ``FUNCTION <name>`` patterns.
    """
    collector = _FieldCollector()
    _collect_operands(stmt, collector)

    # IF / PERFORM UNTIL conditions: `IF FUNCTION LENGTH(X) > 3` keeps its
    # operand text on the condition tree, not on the statement's operands.
    for attr in ("condition", "until_condition"):
        condition = getattr(stmt, attr, None)
        if condition is not None and not isinstance(condition, str):
            _collect_condition(condition, collector)

    # ComputeStatement.expression (stored as space-joined token values)
    collector.add_unquoted(getattr(stmt, "expression", None))

    # MoveStatement.source (stored as concatenated token values, no spaces).
    # Skip it when it is already present in operands to avoid double-counting
    # FUNCTION occurrences from the same canonical source text.
    source = getattr(stmt, "source", None)
    if isinstance(source, str) and source not in stmt.operands:
        collector.add(source)

    # DisplayStatement.display_items
    display_items = getattr(stmt, "display_items", None)
    if isinstance(display_items, list):
        for item in display_items:
            if isinstance(item, str):
                collector.add(item)

    _collect_when_clauses(stmt, collector)
    _collect_inspect_fields(stmt, collector)
    return collector.fields


def function_references(
    stmt: CobolStatement, user_functions: frozenset[str] = frozenset()
) -> list[str]:
    """Names of the functions ``FUNCTION name`` invokes in *stmt*, in order.

    An intrinsic's name is always recognized; so is each of
    *user_functions*, the user-defined functions (FUNCTION-ID units) the
    statement's unit declares in its REPOSITORY paragraph. Any other name is
    only taken when ``FUNCTION`` is a separate word before it, since a
    concatenated ``FUNCTIONX`` may as well be a data name.
    """
    names: list[str] = []
    for text in _collect_text_fields(stmt):
        for match in _FUNCTION_RE.finditer(text):
            name = match.group(2).upper()
            if (
                not match.group(1)
                and name not in _IBM_INTRINSIC_FUNCTIONS
                and name not in user_functions
            ):
                continue
            names.append(name)
    return names


class LanguageEnvironmentAnalyzer:
    """Detect COBOL intrinsic function usage and IBM LE callable service calls.

    Usage::

        from lucille.cobol import parse_cobol
        from lucille.cobol.analysis import LanguageEnvironmentAnalyzer

        result = parse_cobol(source)
        analyzer = LanguageEnvironmentAnalyzer()
        report = analyzer.analyze(result.ast)

        print(report.unique_functions)   # ['LENGTH', 'UPPER-CASE']
        print(report.unique_services)    # ['CEEDATM', 'CEEGMT']
        print(report.uses_language_environment)  # True

    For dynamic ``CALL`` detection, run
    :class:`~lucille.cobol.analysis.value_tracker.DynamicCallAnalyzer` on the
    program **before** calling :meth:`analyze` so that
    ``CallStatement.possible_values`` is populated.
    """

    def analyze(self, program: CobolProgram) -> LEAnalysisResult:
        """Analyse *program* and return an :class:`LEAnalysisResult`.

        Args:
            program: A parsed :class:`~lucille.cobol.models.program.CobolProgram`.

        Returns:
            An :class:`LEAnalysisResult` with all findings.
        """

        result = LEAnalysisResult()
        all_statements = own_statements(program)

        for stmt in all_statements:
            self._check_intrinsic_functions(stmt, result)
            self._check_le_service_call(stmt, result)

        result.caveats = merge_caveats(input_caveats(program), call_caveats(program))
        return result

    # ── Private helpers ────────────────────────────────────────────────────────

    def _check_intrinsic_functions(
        self, stmt: CobolStatement, result: LEAnalysisResult
    ) -> None:
        """Scan *stmt* text fields for FUNCTION keyword usage."""
        texts = _collect_text_fields(stmt)
        for text in texts:
            for match in _FUNCTION_RE.finditer(text):
                func_name = match.group(2).upper()
                if not match.group(1) and func_name not in _IBM_INTRINSIC_FUNCTIONS:
                    continue
                result.intrinsic_usages.append(
                    LEFunctionUsage(
                        function_name=func_name,
                        is_ibm_function=func_name in _IBM_INTRINSIC_FUNCTIONS,
                        statement_type=stmt.statement_type,
                        context_text=text,
                        location=getattr(stmt, "location", None),
                    )
                )

    def _check_le_service_call(
        self, stmt: CobolStatement, result: LEAnalysisResult
    ) -> None:
        """Detect CALL statements that target IBM LE callable services.

        Static calls are matched by the literal program name.  Dynamic calls
        are matched when ``CallStatement.possible_values`` (populated by
        ``DynamicCallAnalyzer``) contains a CEE-prefixed or known LE service
        name.
        """
        if stmt.statement_type != "CALL":
            return

        is_dynamic: bool = getattr(stmt, "is_dynamic", False)
        using_params: list[str] = [
            p.name for p in getattr(stmt, "using_parameters", [])
        ]
        location = getattr(stmt, "location", None)

        candidate_names: list[str] = []

        if is_dynamic:
            # Resolve via DynamicCallAnalyzer-populated possible_values
            possible = getattr(stmt, "possible_values", None) or []
            if isinstance(possible, str):
                possible = [possible]
            for value in possible:
                if not value:
                    continue
                name = str(value).strip("\"'").upper()
                if _is_le_service(name) or _is_cee_prefixed(name):
                    candidate_names.append(name)
        else:
            called = getattr(stmt, "called_program", None)
            if not called:
                return
            name = called.strip("\"'").upper()
            if _is_le_service(name) or _is_cee_prefixed(name):
                candidate_names.append(name)

        # Deduplicate while preserving order
        seen: set[str] = set()
        for service_name in candidate_names:
            if service_name in seen:
                continue
            seen.add(service_name)
            result.le_service_calls.append(
                LEServiceCall(
                    service_name=service_name,
                    is_known_service=_is_le_service(service_name),
                    is_dynamic=is_dynamic,
                    using_params=using_params,
                    location=location,
                    category=_LE_SERVICE_CATEGORY.get(service_name, "unknown"),
                )
            )
