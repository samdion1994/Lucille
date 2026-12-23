"""Boundary inventory: every external touchpoint of a program's PROCEDURE DIVISION.

Phase 2 of program-scoped test-data generation (the `gen-fixtures` initiative
-- see `design/cobol/plans/2026-08-02-program-data-generation-design.md`). Walks the
PROCEDURE DIVISION and emits one :class:`Boundary` per mockable statement
(CALL/DYNCALL, the eight file-op verbs, EXEC SQL/CICS/DLI, console ACCEPT),
using the same `(category, key)` convention lucille mock's own ``mock_surface``
module uses -- the two are independent walks over the same AST that must
agree on keys, not a shared implementation (the dependency direction is
lu mock -> lu cobol, never the reverse; see that module's own
docstring in ``lucille.mock``).

Each boundary's record/field layout is resolved through a
:class:`~lucille.cobol.layout.program.ProgramLayoutIndex`
built for the same program (Phase 1).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .._literals import is_quoted_literal
from .._vocabulary import FIGURATIVE_CONSTANTS
from ..models.program import CobolDivision, CobolProgram
from ..models.sql_statements import (
    ExecSQLStatement,
    FetchStatement,
    _strip_sql_literals_and_comments,
)
from ..models.statements.arithmetic import ArithmeticStatement, ComputeStatement
from ..models.statements.base import (
    ArithmeticExpression,
    ClauseAttr,
    CobolExpression,
    ConditionalExpression,
    FunctionCall,
    LogicalExpression,
    iter_clause_bodies,
)
from ..models.statements.call import CallStatement
from ..models.statements.control import (
    EvaluateStatement,
    IfStatement,
    PerformStatement,
)
from ..models.statements.data import (
    DisplayStatement,
    InitializeStatement,
    MoveStatement,
    SetStatement,
    StringStatement,
    UnstringStatement,
)
from ..models.statements.io import (
    IOAcceptStatement,
    IOCloseStatement,
    IODeleteStatement,
    IOOpenStatement,
    IOReadStatement,
    IORewriteStatement,
    IOStartStatement,
    IOUnlockStatement,
    IOWriteStatement,
)
from ..models.statements.misc import MergeStatement, SortStatement
from ..models.walk import all_paragraphs
from ..parsers.statements.ibm_exec_statements import ExecCicsStatement, ExecImsStatement
from ._cics import cics_identifier_options
from ._files import report_to_file_map, report_writer_files
from ._names import RELAXED_IDENTIFIER_TOKEN_RE, callee_names
from .caveats import input_caveats, merge_caveats
from .host_var_resolver import _QUALIFIED_HOST_VAR_RE
from .value_tracker import DynamicCallAnalyzer

if TYPE_CHECKING:
    # Deferred: lucille.cobol.generators (reached via generators/__init__.py's
    # own import chain) imports this module back at runtime -- see
    # generators/program_fixtures.py, which genuinely constructs
    # BoundaryInventoryAnalyzer -- so a top-level import here would be
    # circular. Every use below is a type annotation only; `from __future__
    # import annotations` keeps it a lazy string at runtime.
    from ..layout.program import ProgramLayoutIndex

# -- statement-walk discipline ------------------------------------------------
#
# Nested bodies (IF arms, inline PERFORM, every handler clause, EVALUATE /
# SEARCH WHEN arms) come from the statement models' canonical
# `iter_clause_bodies()`; this module keeps no attribute list of its own.

# Which of the handler clause attributes signal a *declared error
# handler* on a boundary statement (as opposed to just being a nested-body
# source) -- feeds Boundary.handlers, which later phases use to decide which
# error-status scenarios the program actually has a path for.
_HANDLER_LABELS: tuple[tuple[str, str], ...] = (
    (ClauseAttr.AT_END, "AT_END"),
    (ClauseAttr.INVALID_KEY, "INVALID_KEY"),
    (ClauseAttr.ON_EXCEPTION, "ON_EXCEPTION"),
    (ClauseAttr.ON_OVERFLOW, "ON_OVERFLOW"),
    (ClauseAttr.AT_EOP, "AT_EOP"),
)

# ACCEPT sources that never read the console: system registers and runtime
# values GnuCOBOL resolves without touching stdin. Mirrors lucille mock's
# `_NON_INTERACTIVE_ACCEPT_SOURCES` (re-derived independently, not imported --
# see module docstring).
_NON_INTERACTIVE_ACCEPT_SOURCES = frozenset(
    {
        "DATE",
        "DAY",
        "DAY-OF-WEEK",
        "TIME",
        "COMMAND-LINE",
        "ENVIRONMENT",
        "ENVIRONMENT-VALUE",
        "ARGUMENT-NUMBER",
        "ARGUMENT-VALUE",
    }
)

# SQL types that read data the program did not supply (a boundary that feeds
# the program). Everything else that mutates (INSERT/UPDATE/DELETE) is OUT;
# anything else again (OPEN/CLOSE/COMMIT/ROLLBACK/DECLARE/...) is status-only.
_SQL_IN_TYPES = frozenset({"SELECT", "FETCH"})
_SQL_OUT_TYPES = frozenset({"INSERT", "UPDATE", "DELETE"})


def _into_target_write_names(statement: Any) -> list[str]:
    names: list[str] = []
    for entry in getattr(statement, "into_targets", None) or []:
        if not isinstance(entry, dict):
            continue
        # UNSTRING's ``into_targets`` entries carry the receiving field under
        # "target" (see UnstringStatement.add_into_target); "name" is kept
        # for any hand-built dict shaped the older way.
        name = entry.get("target") or entry.get("name")
        if name:
            names.append(name)
        for key in ("delimiter_var", "count_var"):
            if entry.get(key):
                names.append(entry[key])
    return names


def _write_targets(statement: Any) -> list[str]:
    """Every name `statement` writes to, for the CALL argument-direction ladder.

    ``.targets`` is shared verbatim by MOVE, ADD/SUBTRACT/MULTIPLY/DIVIDE
    (`ArithmeticStatement`), COMPUTE, INITIALIZE, and SET -- a `CALCULATOR`
    subprogram writing its result via `COMPUTE LK-RESULT = ...` is exactly
    why arithmetic must count here, not just MOVE. ``.givings`` covers the
    arithmetic GIVING clause. ``.into_target``/``.into_targets`` covers
    READ INTO and STRING/UNSTRING (the latter a list of dicts).
    """
    names: list[str] = []
    givings = getattr(statement, "givings", None) or []
    if not (isinstance(statement, ArithmeticStatement) and givings):
        # ``ADD A TO B GIVING C`` keeps ``B`` in ``.targets``/``.target``,
        # but with GIVING only ``C`` is stored -- ``B`` is merely read.
        names.extend(getattr(statement, "targets", None) or [])
        single = getattr(statement, "target", None)
        if single:
            names.append(single)
    names.extend(givings)
    remainder = getattr(statement, "remainder", None)
    if isinstance(remainder, str) and remainder:
        names.append(remainder)
    into_target = getattr(statement, "into_target", None)
    if into_target:
        names.append(into_target)
    names.extend(_into_target_write_names(statement))
    if isinstance(statement, (StringStatement, UnstringStatement)):
        # POINTER is read *and* written; TALLYING is incremented in place.
        for attr in ("pointer_variable", "tallying_variable"):
            value = getattr(statement, attr, None)
            if value:
                names.append(value)
    return names


def _arithmetic_read_names(statement: ArithmeticStatement) -> list[str]:
    receivers = {name.upper() for name in statement.givings}
    remainder = getattr(statement, "remainder", None)  # DIVIDE only
    if isinstance(remainder, str) and remainder:
        receivers.add(remainder.upper())
    return [op for op in statement.operands if op.upper() not in receivers]


def _compute_read_names(statement: ComputeStatement) -> list[str]:
    tree = statement.expression_tree
    names = _condition_field_names(tree) if isinstance(tree, CobolExpression) else []
    # The string form is always captured; tokenizing it over-approximates
    # (a FUNCTION name is included too) but every name is only ever
    # compared against the argument, and it covers tree shapes the walk
    # above skips.
    text = statement.expression
    if isinstance(text, str):
        names.extend(RELAXED_IDENTIFIER_TOKEN_RE.findall(text))
    return names


def _unstring_read_names(statement: UnstringStatement) -> list[str]:
    names = list(statement.delimiters)
    for value in (
        statement.source_operand,
        statement.pointer_variable,
        statement.tallying_variable,
    ):
        if value:
            names.append(value)
    return names


def _write_shaped_read_names(statement: Any) -> list[str] | None:
    """Names a write-shaped statement *reads* (its own write targets excluded
    unless the verb also reads them), or None when this module cannot tell
    precisely for this statement type.

    - MOVE reads its ``.source``.
    - ADD/SUBTRACT/MULTIPLY/DIVIDE read every operand except the GIVING and
      REMAINDER receivers: without GIVING the TO/FROM/BY/INTO target is both
      read and written (``ADD A TO B`` computes ``B + A``).
    - COMPUTE reads every name in its expression.
    - STRING reads its sending operands, identifier delimiters and POINTER;
      UNSTRING its source, delimiters, POINTER and TALLYING counter.
    - SET reads its ``.value`` (and the target too for UP BY / DOWN BY).
    - INITIALIZE reads its REPLACING ... BY values.
    """
    if isinstance(statement, MoveStatement):
        source = statement.source
        return [source] if isinstance(source, str) and source else []
    if isinstance(statement, ArithmeticStatement):
        return _arithmetic_read_names(statement)
    if isinstance(statement, ComputeStatement):
        return _compute_read_names(statement)
    if isinstance(statement, StringStatement):
        names = list(statement.operands) + list(statement.delimiters)
        if statement.pointer_variable:
            names.append(statement.pointer_variable)
        return names
    if isinstance(statement, UnstringStatement):
        return _unstring_read_names(statement)
    if isinstance(statement, SetStatement):
        names = [statement.value] if statement.value else []
        if statement.set_type in ("UP_BY", "DOWN_BY"):
            names.extend(statement.targets)
        return names
    if isinstance(statement, InitializeStatement):
        return [
            clause["by_value"]
            for clause in statement.replacing_clauses
            if clause.get("by_value")
        ]
    return None


def _procedure_using_names(ast: CobolProgram) -> list[str]:
    """The callee's ``PROCEDURE DIVISION USING`` operands, uppercased and in
    calling order -- without the ``RETURNING`` item the parser keeps in the
    same list (see ``ProgramSignatureExtractor``)."""
    procedure = ast.get_division("PROCEDURE")
    if procedure is None:
        return []
    names = [
        str(name).strip().upper()
        for name in procedure.get_metadata("using_parameters") or []
        if str(name).strip()
    ]
    if "RETURNING" in names:
        names = names[: names.index("RETURNING")]
    return names


def _condition_field_names(expr: CobolExpression | None) -> list[str]:
    """Every bare operand string anywhere in *expr*'s tree (over-approximates
    -- a literal like ``"Y"`` is included too -- but the caller only ever
    looks these up against a name map, so a stray literal simply never
    matches anything real). Shared with ``constraints.py``, which imports it
    from here (the dependency runs constraints -> boundary_inventory, never
    the other way round).

    Walks every expression shape the parser can nest an operand under --
    ``ConditionalExpression``/``ArithmeticExpression`` (``left_operand``/
    ``right_operand``, either a bare string or another expression) and
    ``FunctionCall`` (``arguments``) -- not just the top-level comparison, so
    a name buried in ``A + B = C`` or ``FUNCTION UPPER-CASE(WS-X)`` is not
    silently invisible to the read scan below.
    """
    if expr is None:
        return []
    if isinstance(expr, LogicalExpression):
        return _condition_field_names(expr.left_condition) + _condition_field_names(
            expr.right_condition
        )
    if isinstance(expr, (ConditionalExpression, ArithmeticExpression)):
        names = []
        for operand in (expr.left_operand, expr.right_operand):
            if isinstance(operand, str) and operand.strip():
                names.append(operand.strip())
            elif isinstance(operand, CobolExpression):
                names.extend(_condition_field_names(operand))
        return names
    if isinstance(expr, FunctionCall):
        names = []
        for argument in expr.arguments:
            if isinstance(argument, str) and argument.strip():
                names.append(argument.strip())
            elif isinstance(argument, CobolExpression):
                names.extend(_condition_field_names(argument))
        return names
    return []


def _selector_read_names(selector: Any) -> list[str]:
    if not isinstance(selector, dict):
        return []
    names: list[str] = []
    for key in ("value", "start", "end"):
        value = selector.get(key)
        if isinstance(value, str) and value.strip():
            names.append(value.strip())
    text = selector.get("text")
    if isinstance(text, str):
        # Over-approximates (a literal word is included too),
        # harmless since every name is looked up against the
        # layout index.
        names.extend(RELAXED_IDENTIFIER_TOKEN_RE.findall(text))
    return names


def _evaluate_read_names(statement: EvaluateStatement) -> list[str]:
    names: list[str] = []
    for subject in statement.subjects:
        if isinstance(subject, str):
            if subject.strip():
                names.append(subject.strip())
        elif isinstance(subject, CobolExpression):
            names.extend(_condition_field_names(subject))
    for clause in statement.when_clauses:
        for selector in clause.selectors:
            names.extend(_selector_read_names(selector))
    return names


def _condition_read_names(statement: Any) -> list[str]:
    """Names a branching statement *reads* in its own condition -- an IF's
    condition tree, a PERFORM UNTIL's guard, an EVALUATE's subjects and its
    WHEN selectors. None of these reach the statement's generic
    ``.operands`` bag (an IfStatement's is empty), so a CALL argument whose
    only later use is ``IF WS-RC = 'Y'`` used to look unread."""
    if isinstance(statement, IfStatement):
        return _condition_field_names(statement.condition)
    if isinstance(statement, PerformStatement):
        until = statement.until_condition
        return _condition_field_names(getattr(until, "condition_tree", None))
    if isinstance(statement, EvaluateStatement):
        return _evaluate_read_names(statement)
    return []


_WRITE_SHAPED_ATTRS = ("targets", "givings", "target", "into_target", "into_targets")


def _is_write_shaped(statement: Any) -> bool:
    """True for a statement type this module knows how to read *precisely*
    (MOVE/arithmetic/COMPUTE/INITIALIZE/SET/READ-INTO/STRING/UNSTRING).

    Its generic ``.operands`` list also contains its own write targets (a
    MOVE's ``.operands`` holds both source and target), so a write-shaped
    statement's "did this read `arg`" check must use only its own read-only
    attribute (MOVE's ``.source``), never the generic operands fallback --
    otherwise a plain write would be misread as a read of the same name.
    """
    return any(getattr(statement, attr, None) for attr in _WRITE_SHAPED_ATTRS)


_FILE_OP_SPECS = (
    (IOReadStatement, "READ"),
    (IOWriteStatement, "WRITE"),
    (IORewriteStatement, "REWRITE"),
    (IOOpenStatement, "OPEN"),
    (IOCloseStatement, "CLOSE"),
    (IODeleteStatement, "DELETE"),
    (IOStartStatement, "START"),
    (IOUnlockStatement, "UNLOCK"),
)


@dataclass(frozen=True)
class BoundaryRef:
    """Identifies one boundary site: what it is, and where in the source."""

    category: str  # CALL DYNCALL OPEN CLOSE READ WRITE REWRITE DELETE
    # START UNLOCK SQL CICS DLI ACCEPT
    key: str
    paragraph: str | None
    line: int | None


#: Figurative constants a CALL may pass (``BY CONTENT ZERO``): constants, not
#: data items the layout index could hold (#582).
_FIGURATIVE_ARGUMENTS = FIGURATIVE_CONSTANTS
_NUMERIC_ARGUMENT_RE = re.compile(r"[+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)")
_LENGTH_OF_RE = re.compile(r"LENGTH\s+OF\s+\S", re.IGNORECASE)
_ADDRESS_OF_RE = re.compile(r"ADDRESS\s+OF\s+(.+)", re.IGNORECASE | re.DOTALL)


def call_argument_data_name(name: str) -> str | None:
    """The data item a CALL argument's text names, or None when it names none.

    ``OMITTED`` is an empty argument position; a quoted, numeric or ALL
    literal, a figurative constant, ``LENGTH OF x`` (a compiler-computed
    value) and ``FUNCTION f(...)`` (#579) are constants the caller supplies.
    ``ADDRESS OF x`` points at ``x``, so it resolves against ``x`` (#582).
    Everything else is the argument text itself.
    """
    text = name.strip()
    upper = text.upper()
    if not text or upper == "OMITTED":
        return None
    if is_quoted_literal(text) or _NUMERIC_ARGUMENT_RE.fullmatch(text):
        return None
    if upper in _FIGURATIVE_ARGUMENTS or upper.startswith(("ALL ", "FUNCTION ")):
        return None
    if _LENGTH_OF_RE.match(text):
        return None
    address = _ADDRESS_OF_RE.fullmatch(text)
    if address is not None:
        return address.group(1).strip()
    return text


@dataclass
class CallArg:
    """One CALL/DYNCALL USING argument, with its resolved data direction."""

    name: str
    passing_mode: str  # REFERENCE | CONTENT | VALUE
    direction: str  # IN | OUT | BIDIRECTIONAL | NONE (an OMITTED position)
    provenance: str  # "by-content-rule" | "callee-source" | "caller-dataflow"
    # | "assumed-bidirectional" | "giving-parameter" | "constant" | "omitted"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "passing_mode": self.passing_mode,
            "direction": self.direction,
            "provenance": self.provenance,
        }


@dataclass
class Boundary:
    """One mockable boundary statement, with its resolved layout/direction."""

    ref: BoundaryRef
    direction: str  # IN | OUT | STATUS_ONLY | BIDIRECTIONAL
    record_names: list[str] = field(default_factory=list)
    status_field: str | None = None
    handlers: list[str] = field(default_factory=list)
    call_args: list[CallArg] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    #: The data items an EXEC CICS names in RESP / RESP2, which CICS sets to
    #: the command's response (0, DFHRESP(NORMAL), when it succeeds).
    response_fields: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.ref.category,
            "key": self.ref.key,
            "paragraph": self.ref.paragraph,
            "line": self.ref.line,
            "direction": self.direction,
            "record_names": list(self.record_names),
            "status_field": self.status_field,
            "handlers": list(self.handlers),
            "call_args": [a.to_dict() for a in self.call_args],
            "unresolved": list(self.unresolved),
        }


@dataclass
class BoundaryReport:
    program_name: str | None
    boundaries: list[Boundary] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    #: What the walk could not see (see :mod:`.caveats`). ``to_dict`` lists
    #: these, then every ``unresolved`` note, then one sentence naming the
    #: boundaries with an ``unresolved`` note of their own.
    caveats: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        partial = [b.ref.key for b in self.boundaries if b.unresolved]
        return {
            "program_name": self.program_name,
            "boundaries": [b.to_dict() for b in self.boundaries],
            "unresolved": list(self.unresolved),
            "caveats": merge_caveats(
                self.caveats,
                self.unresolved,
                (
                    [
                        f"{len(partial)} boundary statement(s) only partly resolved "
                        f"(see each one's unresolved): {', '.join(partial)}"
                    ]
                    if partial
                    else []
                ),
            ),
        }


#: Characters that continue one SQL/CICS/DLI name; mirrors lucille mock's
#: ``_EXEC_NAME_CHARS``, the set its EXEC key matcher ends a key on.
_EXEC_NAME_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_#@$"
)


def _prefix_ends_on_name(prefix: str, text: str) -> bool:
    """`prefix` starts `text` and ends where `text`'s name ends too: the rule
    lu mock matches an EXEC key by, so `FETCH C1` is no prefix of
    `FETCH C10 ...` but `READ A` is one of `READ A(X)`."""
    if not text.startswith(prefix):
        return False
    return len(text) == len(prefix) or not (
        prefix[-1] in _EXEC_NAME_CHARS and text[len(prefix)] in _EXEC_NAME_CHARS
    )


class BoundaryInventoryAnalyzer:
    """Walks a program's PROCEDURE DIVISION and inventories its boundaries.

    ``analyze(ast, index, callee_indexes=None)`` -- ``index`` is the Phase 1
    :class:`ProgramLayoutIndex` built for the *same* program; ``callee_indexes``
    optionally maps an uppercased called-program name to that callee's own
    index (built separately, e.g. from ``--callee-path`` or a sibling
    ``CobolProgram.contained_programs`` entry), enabling the CALL
    argument-direction ladder's "callee source available" rung.
    """

    def __init__(self) -> None:
        # Full normalized command texts of every SQL/CICS/DLI site in the
        # program under analysis, collected up-front by analyze() so
        # `_unique_prefix` keys are computed against every OTHER same-category
        # site's FULL text -- order-independent and prefix-unique -- rather
        # than against previously *assigned* (already-shortened) keys, which
        # made keys depend on walk order and let an early site keep a key
        # that was a prefix of a later sibling's text.
        self._exec_texts: dict[str, list[str]] = {}
        # Report Writer report / report-group name -> its report file.
        self._report_to_file: dict[str, str] = {}

    def analyze(
        self,
        ast: CobolProgram,
        index: ProgramLayoutIndex,
        *,
        callee_indexes: dict[str, ProgramLayoutIndex] | None = None,
        callee_asts: dict[str, CobolProgram] | None = None,
    ) -> BoundaryReport:
        report = BoundaryReport(
            program_name=ast.program_name, caveats=input_caveats(ast)
        )
        # Phase 1's own gaps (an unownable FILE SECTION record, a SELECT
        # with no matching FD/SD) are program-level layout facts, not
        # boundary-walk facts -- but they are exactly the kind of thing a
        # consumer of this report must not have silently dropped underneath
        # it, so they ride along on the boundary report too.
        report.unresolved.extend(index.unresolved)
        procedure = ast.get_division("PROCEDURE")
        if procedure is None:
            return report

        DynamicCallAnalyzer().analyze(ast)

        self._exec_texts = self._collect_exec_texts(procedure)
        self._report_to_file = report_to_file_map(ast)

        for paragraph in all_paragraphs(procedure):
            statements = paragraph.statements
            for position, statement in enumerate(statements):
                self._visit(
                    statement,
                    paragraph.paragraph_name,
                    index,
                    report,
                    callee_indexes or {},
                    callee_asts or {},
                    enclosing_statements=statements,
                    position=position,
                )
        return report

    # -- traversal ------------------------------------------------------

    def _collect_exec_texts(
        self, procedure_division: CobolDivision
    ) -> dict[str, list[str]]:
        """Pre-pass: the full normalized command text of every SQL/CICS/DLI
        site in the program, per category, so key assignment can compare each
        site against all OTHER sites' full texts (see ``__init__``)."""
        texts: dict[str, list[str]] = {"SQL": [], "CICS": [], "DLI": []}

        def visit(statement: Any) -> None:
            # Same dispatch precedence as _classify (SQL before CICS/DLI).
            if isinstance(statement, ExecSQLStatement):
                sql_type = (statement.sql_type or "").upper()
                texts["SQL"].append(statement.sql_text or sql_type)
            elif isinstance(statement, ExecCicsStatement):
                texts["CICS"].append(
                    f"{statement.cics_command} {statement.cics_text}".strip()
                )
            elif isinstance(statement, ExecImsStatement):
                texts["DLI"].append(
                    f"{statement.ims_command} {statement.ims_text}".strip()
                )
            for nested_list in self._nested_statement_lists(statement):
                for nested in nested_list:
                    visit(nested)

        for paragraph in all_paragraphs(procedure_division):
            for statement in paragraph.statements:
                visit(statement)
        return texts

    def _other_texts(self, category: str, text: str) -> list[str]:
        """All same-category sites' full texts, minus one occurrence of this
        site's own -- what its key's uniqueness must be judged against."""
        others = list(self._exec_texts.get(category, []))
        if text in others:
            others.remove(text)
        return others

    @staticmethod
    def _nested_statement_lists(statement: Any) -> list[list[Any]]:
        return [body.statements for body in iter_clause_bodies(statement)]

    def _visit(
        self,
        statement: Any,
        paragraph_name: str,
        index: ProgramLayoutIndex,
        report: BoundaryReport,
        callee_indexes: dict[str, ProgramLayoutIndex],
        callee_asts: dict[str, CobolProgram],
        *,
        enclosing_statements: list[Any],
        position: int,
    ) -> None:
        self._classify(
            statement,
            paragraph_name,
            index,
            report,
            callee_indexes,
            callee_asts,
            enclosing_statements,
            position,
        )
        for nested_list in self._nested_statement_lists(statement):
            for nested_position, nested_statement in enumerate(nested_list):
                self._visit(
                    nested_statement,
                    paragraph_name,
                    index,
                    report,
                    callee_indexes,
                    callee_asts,
                    enclosing_statements=nested_list,
                    position=nested_position,
                )

    # -- per-statement classification ------------------------------------

    @staticmethod
    def _classify_sort_or_merge(
        statement: SortStatement | MergeStatement,
        paragraph_name: str,
        report: BoundaryReport,
    ) -> None:
        # SORT/MERGE USING reads whole files and GIVING writes them, but
        # neither is a boundary lucille mock's mock surface knows (#498,
        # pending a decision on its key/category).  Say so, rather than
        # report full coverage for a program whose only I/O this is.
        verb = "SORT" if isinstance(statement, SortStatement) else "MERGE"
        for phrase, files in (
            ("USING", statement.using_files),
            ("GIVING", statement.giving_files),
        ):
            for file_name in files:
                report.unresolved.append(
                    f"{verb} {phrase} file {file_name.upper()} in "
                    f"{paragraph_name} is not modelled as a boundary: no "
                    "fixture or expectation is generated for it"
                )

    def _classify(
        self,
        statement: Any,
        paragraph_name: str,
        index: ProgramLayoutIndex,
        report: BoundaryReport,
        callee_indexes: dict[str, ProgramLayoutIndex],
        callee_asts: dict[str, CobolProgram],
        enclosing_statements: list[Any],
        position: int,
    ) -> None:
        line = statement.location.line if statement.location else None

        def ref(category: str, key: str) -> BoundaryRef:
            return BoundaryRef(
                category=category, key=key, paragraph=paragraph_name, line=line
            )

        for statement_type, category in _FILE_OP_SPECS:
            if isinstance(statement, statement_type):
                self._classify_file_op(statement, category, ref, index, report)
                return

        if isinstance(statement, (SortStatement, MergeStatement)):
            self._classify_sort_or_merge(statement, paragraph_name, report)
            return

        if isinstance(statement, CallStatement):
            self._classify_call(
                statement,
                ref,
                index,
                report,
                callee_indexes,
                callee_asts,
                enclosing_statements,
                position,
            )
            return

        if isinstance(statement, ExecSQLStatement):
            self._classify_sql(statement, ref, index, report)
            return

        if isinstance(statement, ExecCicsStatement):
            self._classify_cics(statement, ref, index, report)
            return

        if isinstance(statement, ExecImsStatement):
            self._classify_dli(statement, ref, index, report)
            return

        if isinstance(statement, IOAcceptStatement):
            self._classify_accept(statement, ref, index, report)
            return

        if getattr(statement, "statement_type", None) == "GENERATE" and (
            report_writer_files(statement, self._report_to_file)
        ):
            # Report Writer: GENERATE writes a report line (or a whole
            # report) to the file whose ``FD ... REPORT IS`` names it -- the
            # program's output, so an OUT boundary keyed on the group or
            # report it names, like WRITE on its record (#499). A report
            # group is no FILE SECTION record, so no record layout.
            report.boundaries.append(
                Boundary(
                    ref=ref("WRITE", str(statement.report_name).upper()),
                    direction="OUT",
                )
            )
            return

        # DisplayStatement and everything else: not a mockable boundary.
        _ = DisplayStatement  # referenced for clarity of scope, no action

    @staticmethod
    def _handlers_present(statement: Any) -> list[str]:
        return [
            label for attr, label in _HANDLER_LABELS if getattr(statement, attr, None)
        ]

    @staticmethod
    def _classify_open_close(
        statement: Any,
        category: str,
        ref: Any,
        index: ProgramLayoutIndex,
        report: BoundaryReport,
        handlers: list[str],
    ) -> None:
        for file_name in getattr(statement, "file_names", []) or []:
            if not file_name:
                continue
            # OPEN/CLOSE carry no data payload but do set the file's
            # declared FILE STATUS field -- resolved the same way the
            # READ/DELETE/START/UNLOCK branch below does, so a later
            # phase (ScenarioPlanner's "OPEN -> FILE STATUS 35" error
            # family) can actually target it.
            facts = index.file_facts(file_name)
            report.boundaries.append(
                Boundary(
                    ref=ref(category, file_name.upper()),
                    direction="STATUS_ONLY",
                    status_field=(
                        facts.file_status_field if facts is not None else None
                    ),
                    handlers=handlers,
                )
            )

    @staticmethod
    def _classify_write_rewrite(
        statement: Any,
        category: str,
        ref: Any,
        index: ProgramLayoutIndex,
        report: BoundaryReport,
        handlers: list[str],
    ) -> None:
        record_name = getattr(statement, "record_name", None)
        if not record_name:
            report.unresolved.append(
                f"{category} in {ref(category, '').paragraph}: no record name"
            )
            return
        # WRITE/REWRITE name the whole *record* (COBOL syntax, not the
        # FD) -- a group item, which flatten_record/resolve() never
        # indexes on its own name (it only emits FieldSpecs for
        # elementary leaves). record_named() looks up the group itself.
        record = index.record_named(record_name)
        record_names = [record.name] if record else []
        gaps: list[str] = []
        if not record:
            gaps.append(
                f"{category} {record_name}: record not resolvable in layout index"
            )
            report.unresolved.extend(gaps)
        # The FILE STATUS of the FD the record belongs to: a WRITE or
        # REWRITE sets it like any other operation on the file.
        fd_file = record.get_metadata("fd_file_name") if record else None
        write_facts = index.file_facts(str(fd_file)) if fd_file else None
        report.boundaries.append(
            Boundary(
                ref=ref(category, record_name.upper()),
                direction="OUT",
                record_names=record_names,
                status_field=(
                    write_facts.file_status_field if write_facts is not None else None
                ),
                handlers=handlers,
                unresolved=gaps,
            )
        )

    @staticmethod
    def _classify_read(
        statement: Any,
        file_name: str,
        ref: Any,
        index: ProgramLayoutIndex,
        report: BoundaryReport,
        status_field: str | None,
        handlers: list[str],
    ) -> None:
        record_names: list[str] = []
        into_target = getattr(statement, "into_target", None)
        if into_target:
            # INTO names a whole record (typically a WORKING-STORAGE
            # group the FD's record gets copied into), not a field.
            into_record = index.record_named(into_target)
            if into_record:
                record_names = [into_record.name]
        if not record_names:
            record_names = [r.name for r in index.records_for_file(file_name)]
        gaps: list[str] = []
        if not record_names:
            gaps.append(f"READ {file_name}: no record layout resolvable")
            report.unresolved.extend(gaps)
        report.boundaries.append(
            Boundary(
                ref=ref("READ", file_name.upper()),
                direction="IN",
                record_names=record_names,
                status_field=status_field,
                handlers=handlers,
                unresolved=gaps,
            )
        )

    def _classify_file_op(
        self,
        statement: Any,
        category: str,
        ref: Any,
        index: ProgramLayoutIndex,
        report: BoundaryReport,
    ) -> None:
        handlers = self._handlers_present(statement)

        if category in ("OPEN", "CLOSE"):
            self._classify_open_close(statement, category, ref, index, report, handlers)
            return

        if category in ("WRITE", "REWRITE"):
            self._classify_write_rewrite(
                statement, category, ref, index, report, handlers
            )
            return

        # READ / DELETE / START / UNLOCK: keyed on the file name.
        file_name = getattr(statement, "file_name", None)
        if not file_name:
            report.unresolved.append(f"{category}: no file name")
            return

        facts = index.file_facts(file_name)
        status_field = facts.file_status_field if facts is not None else None

        if category == "READ":
            self._classify_read(
                statement, file_name, ref, index, report, status_field, handlers
            )
            return

        # DELETE / START / UNLOCK: no data payload, status-only.
        record_names = (
            [facts.record_key] if facts is not None and facts.record_key else []
        )
        report.boundaries.append(
            Boundary(
                ref=ref(category, file_name.upper()),
                direction="STATUS_ONLY",
                record_names=record_names,
                status_field=status_field,
                handlers=handlers,
            )
        )

    # -- CALL / DYNCALL ---------------------------------------------------

    def _classify_call(
        self,
        statement: CallStatement,
        ref: Any,
        index: ProgramLayoutIndex,
        report: BoundaryReport,
        callee_indexes: dict[str, ProgramLayoutIndex],
        callee_asts: dict[str, CobolProgram],
        enclosing_statements: list[Any],
        position: int,
    ) -> None:
        is_dynamic = bool(getattr(statement, "is_dynamic", False))
        name = statement.called_program or ""
        category = "DYNCALL" if is_dynamic else "CALL"
        # Static CALL keys keep the literal's original case (COBOL program
        # names are written case-sensitively); dynamic CALL keys -- COBOL
        # identifiers -- are uppercased. Mirrors lucille mock's own asymmetry so
        # both walks agree on the same key for the same site.
        key = name.upper() if is_dynamic else name

        handlers = self._handlers_present(statement)
        call_args = self._resolve_call_args(
            statement,
            index,
            callee_indexes,
            callee_asts,
            enclosing_statements,
            position,
        )

        boundary = Boundary(
            ref=ref(category, key),
            direction="",  # per-arg; no single statement-level direction
            handlers=handlers,
            call_args=call_args,
        )
        if is_dynamic:
            possible = callee_names(getattr(statement, "possible_values", None) or [])
            if not name:
                report.unresolved.append("dynamic CALL with no identifier captured")
            elif not possible:
                report.unresolved.append(
                    f"dynamic CALL {name}: no possible target values resolved"
                )
        elif not name:
            report.unresolved.append("CALL with no program name captured")

        report.boundaries.append(boundary)

    def _resolve_call_args(
        self,
        statement: CallStatement,
        index: ProgramLayoutIndex,
        callee_indexes: dict[str, ProgramLayoutIndex],
        callee_asts: dict[str, CobolProgram],
        enclosing_statements: list[Any],
        position: int,
    ) -> list[CallArg]:
        args: list[CallArg] = []
        callee_index = None
        callee_ast = None
        if not statement.is_dynamic and statement.called_program:
            key = statement.called_program.upper().strip("\"'")
            callee_index = callee_indexes.get(key)
            callee_ast = callee_asts.get(key)

        for i, param in enumerate(statement.using_parameters):
            mode = (param.passing_mode or "REFERENCE").upper()
            if param.name.strip().upper() == "OMITTED":
                # An empty position (#582): no data either way, but it keeps
                # its place so later arguments pair with the right LINKAGE 01.
                args.append(
                    CallArg(
                        name=param.name,
                        passing_mode=mode,
                        direction="NONE",
                        provenance="omitted",
                    )
                )
                continue
            data_name = call_argument_data_name(param.name)
            if data_name is None and mode == "REFERENCE":
                # A literal / figurative / LENGTH OF passed BY REFERENCE: the
                # caller supplies a constant; nothing it holds comes back.
                args.append(
                    CallArg(
                        name=param.name,
                        passing_mode=mode,
                        direction="OUT",
                        provenance="constant",
                    )
                )
                continue
            if mode in ("CONTENT", "VALUE"):
                args.append(
                    CallArg(
                        name=param.name,
                        passing_mode=mode,
                        direction="OUT",
                        provenance="by-content-rule",
                    )
                )
                continue

            if callee_index is not None and callee_ast is not None:
                direction = self._callee_source_direction(i, callee_index, callee_ast)
                if direction is not None:
                    args.append(
                        CallArg(
                            name=param.name,
                            passing_mode=mode,
                            direction=direction,
                            provenance="callee-source",
                        )
                    )
                    continue

            direction, provenance = self._caller_dataflow_direction(
                data_name or param.name, index, enclosing_statements, position
            )
            args.append(
                CallArg(
                    name=param.name,
                    passing_mode=mode,
                    direction=direction,
                    provenance=provenance,
                )
            )

        for name in (statement.returning_parameter, statement.giving_parameter):
            if name:
                args.append(
                    CallArg(
                        name=name,
                        passing_mode="REFERENCE",
                        direction="IN",
                        provenance="giving-parameter",
                    )
                )

        return args

    @staticmethod
    def _callee_source_direction(
        position: int, callee_index: ProgramLayoutIndex, callee_ast: CobolProgram
    ) -> str | None:
        """Rung 2: does the callee write to its Nth LINKAGE 01 at all?

        v1 simplification (stated in the parent plan): writes-at-all -> IN
        (the callee produces a value the caller needs back), reads-only ->
        OUT (the caller's own value passes through unchanged). No attempt is
        made here to distinguish "writes after reading" (BIDIRECTIONAL);
        that refinement is left to a later phase.
        """
        linkage_records = callee_index.linkage_records()
        # The Nth argument binds to the Nth name of the callee's
        # `PROCEDURE DIVISION USING`, not to its Nth LINKAGE 01 in source
        # order -- the two differ whenever LINKAGE is declared in another
        # order or holds items no USING names (SET ADDRESS OF targets).
        # Declaration order is only the fallback for a callee with no USING.
        formals = _procedure_using_names(callee_ast)
        if formals:
            if position >= len(formals):
                return None
            by_name = {record.name.upper(): record for record in linkage_records}
            found = by_name.get(formals[position])
            if found is None:
                return None
            linkage_root = found
        else:
            if position >= len(linkage_records):
                return None
            linkage_root = linkage_records[position]
        candidate_names = {linkage_root.name.upper()}
        for child in linkage_root.get_all_children():
            candidate_names.add(child.name.upper())

        for statement in callee_ast.get_all_statements():
            for target in _write_targets(statement):
                if target and target.upper() in candidate_names:
                    return "IN"
        return "OUT"

    @staticmethod
    def _name_touches_arg(
        name: str | None,
        arg_name: str,
        arg_path: tuple[str, ...],
        index: ProgramLayoutIndex,
    ) -> bool:
        if not name:
            return False
        if name.upper() == arg_name.upper():
            return True
        other = index.resolve(name)
        other_path = other.spec.path if other else (name.upper(),)
        shorter, longer = sorted((arg_path, other_path), key=len)
        return longer[: len(shorter)] == shorter

    @classmethod
    def _after_call_effect(
        cls,
        statement: Any,
        arg_name: str,
        arg_path: tuple[str, ...],
        index: ProgramLayoutIndex,
    ) -> str | None:
        if _is_write_shaped(statement):
            # A write-shaped statement's generic ``.operands`` also holds
            # its own write targets, so its reads come from the per-type
            # read list -- checked *before* its writes, since a verb
            # like ``ADD X TO ARG`` reads ARG before storing into it.
            reads = _write_shaped_read_names(statement)
            if reads is None:
                # A write-shaped type this module cannot read precisely:
                # an operand naming arg that is not one of its write
                # targets may be a read -- do not grade it OUT on a guess.
                writes = _write_targets(statement)
                if any(
                    cls._name_touches_arg(op, arg_name, arg_path, index)
                    for op in getattr(statement, "operands", None) or []
                    if op not in writes
                ):
                    return "uncertain"
            elif any(
                cls._name_touches_arg(name, arg_name, arg_path, index) for name in reads
            ):
                return "read"
            if any(
                cls._name_touches_arg(t, arg_name, arg_path, index)
                for t in _write_targets(statement)
            ):
                return "write"
            return None
        if any(
            cls._name_touches_arg(t, arg_name, arg_path, index)
            for t in _write_targets(statement)
        ):
            return "write"
        if any(
            cls._name_touches_arg(op, arg_name, arg_path, index)
            for op in getattr(statement, "operands", None) or []
        ):
            return "read"
        if any(
            cls._name_touches_arg(name, arg_name, arg_path, index)
            for name in _condition_read_names(statement)
        ):
            return "read"
        return None

    @classmethod
    def _caller_dataflow_direction(
        cls,
        arg_name: str,
        index: ProgramLayoutIndex,
        enclosing_statements: list[Any],
        position: int,
    ) -> tuple[str, str]:
        """Rung 3: last write before the CALL / first read after it, in the
        enclosing paragraph's own statement list (source order).

        A write to a *parent group* counts as a write to `arg_name` (and vice
        versa for a read) -- checked by comparing `FieldSpec.path` prefixes
        through the layout index, not by bare string equality.
        """
        resolved_arg = index.resolve(arg_name)
        arg_path = resolved_arg.spec.path if resolved_arg else (arg_name.upper(),)

        wrote_before = any(
            cls._name_touches_arg(t, arg_name, arg_path, index)
            for statement in enclosing_statements[:position]
            for t in _write_targets(statement)
        )

        effect: str | None = None
        for statement in enclosing_statements[position + 1 :]:
            effect = cls._after_call_effect(statement, arg_name, arg_path, index)
            if effect is not None:
                break

        if effect == "uncertain":
            return "BIDIRECTIONAL", "assumed-bidirectional"
        read_after = effect == "read"
        if wrote_before and not read_after:
            return "OUT", "caller-dataflow"
        if read_after and not wrote_before:
            return "IN", "caller-dataflow"
        if wrote_before and read_after:
            return "BIDIRECTIONAL", "caller-dataflow"
        if effect == "write":
            # Written only after the call, never before or read from --
            # nothing observed the caller-supplied value, so it is the
            # callee that must be producing it.
            return "IN", "caller-dataflow"
        return "BIDIRECTIONAL", "assumed-bidirectional"

    # -- EXEC SQL / CICS / DLI -------------------------------------------

    @staticmethod
    def _unique_prefix(match_text: str, others: list[str]) -> str:
        """Shortest word-prefix of `match_text` no other same-category site
        shares -- mirrors lucille mock's `generator._unique_prefix` (re-derived
        independently; see module docstring)."""
        words = match_text.split()
        if not words:
            return ""
        # The prefix is built from whitespace-split words, so the other
        # texts must be compared in the same collapsed form: a raw text
        # still holds its line breaks (`... MAPSET ( X ) \n FROM ...`), so
        # a prefix spanning one never matched it and two multi-line sites
        # differing only after a line break got the same key.
        others = [" ".join(other.split()) for other in others]
        for length in range(1, len(words) + 1):
            prefix = " ".join(words[:length])
            if not any(_prefix_ends_on_name(prefix, o) for o in others):
                return prefix
        return " ".join(words)

    @staticmethod
    def _resolve_display_name(name: str, index: ProgramLayoutIndex) -> str | None:
        """Resolve *name* whether it names an elementary field or a whole
        record/group -- an SQL host variable, ACCEPT target, or CICS/DLI
        operand can legally be either, but `index.resolve()` alone only ever
        finds elementary fields (`flatten_record` emits no `FieldSpec` for a
        group item; `record_named()` exists precisely to fill that gap --
        see .okf/generators.md)."""
        resolved = index.resolve(name)
        if resolved:
            return resolved.spec.qualified_name
        record = index.record_named(name)
        return record.name if record else None

    def _classify_sql(
        self,
        statement: ExecSQLStatement,
        ref: Any,
        index: ProgramLayoutIndex,
        report: BoundaryReport,
    ) -> None:
        sql_type = (statement.sql_type or "").upper()
        # into_variables is unreliable in practice -- an inline
        # "SELECT ... INTO :a FROM t WHERE x = :b" places both :a and :b in
        # host_variables, not into_variables (verified empirically; see
        # .okf/analysis.md). host_variables is therefore the only layout
        # source this uses, for every SQL statement shape.
        host_vars = list(statement.host_variables) + list(
            getattr(statement, "into_variables", []) or []
        )
        # The parser strips a structure qualifier off host_variables
        # (`:REC-A.AMT` arrives as `AMT`), which leaves a name declared under
        # more than one structure unresolvable. Re-read the qualifiers from
        # the SQL text, as HostVariableResolver does, and resolve the dotted
        # `REC-A.AMT` form -- `index.resolve()` accepts it directly.
        qualified: dict[str, list[str]] = {}
        scrubbed = _strip_sql_literals_and_comments(statement.sql_text or "")
        for match in _QUALIFIED_HOST_VAR_RE.finditer(scrubbed):
            if match.group(1):
                dotted = f"{match.group(1)}{match.group(2)}".upper()
                forms = qualified.setdefault(match.group(2).upper(), [])
                if dotted not in forms:
                    forms.append(dotted)
        names: list[str] = []
        for var in dict.fromkeys(v.lstrip(":") for v in host_vars if v):
            names.extend(qualified.get(var.upper(), [var]))
        record_names: list[str] = []
        gaps: list[str] = []
        for var in dict.fromkeys(names):
            display_name = self._resolve_display_name(var, index)
            if display_name:
                record_names.append(display_name)
            elif _is_table_item(var, index):
                gaps.append(
                    f"SQL host variable {var} is a host-variable array (OCCURS): "
                    "unsupported, no fixture generated for it"
                )
            else:
                gaps.append(f"SQL host variable {var} not resolvable in layout index")
        # On the boundary too, not only the report: coverage counts a
        # boundary resolved by its own `unresolved`, and one whose host
        # variables all failed has no fixture (#505).
        report.unresolved.extend(gaps)

        if sql_type in _SQL_IN_TYPES or isinstance(statement, FetchStatement):
            direction = "IN"
        elif sql_type in _SQL_OUT_TYPES:
            direction = "OUT"
        else:
            direction = "STATUS_ONLY"

        text = statement.sql_text or sql_type
        if text:
            key = self._unique_prefix(text, self._other_texts("SQL", text))
        else:
            key = sql_type

        report.boundaries.append(
            Boundary(
                ref=ref("SQL", key),
                direction=direction,
                record_names=record_names,
                status_field="SQLCODE",
                unresolved=gaps,
            )
        )

    def _classify_cics(
        self,
        statement: ExecCicsStatement,
        ref: Any,
        index: ProgramLayoutIndex,
        report: BoundaryReport,
    ) -> None:
        # EXEC CICS has no fixed INTO/FROM attributes -- its data-transfer
        # operand is one of many command-specific keywords captured
        # generically in `.options` (option keyword -> argument text).
        # Resolving it precisely per CICS command is out of scope for this
        # phase; best-effort: try every option value against the layout
        # index, and record what wasn't resolvable rather than guess a
        # direction with false confidence. A quoted argument
        # (``FILE('CUSTFIL')``) is stored without its quotes but names no
        # data item, so only identifier options are tried (#521).
        record_names: list[str] = []
        response_fields: list[str] = []
        for option, option_value in cics_identifier_options(statement).items():
            display_name = self._resolve_display_name(option_value, index)
            if display_name:
                record_names.append(display_name)
                if option.upper() in ("RESP", "RESP2"):
                    response_fields.append(display_name)

        text = f"{statement.cics_command} {statement.cics_text}".strip()
        if text:
            key = self._unique_prefix(text, self._other_texts("CICS", text))
        else:
            key = statement.cics_command

        unresolved: list[str] = []
        if not record_names:
            unresolved.append(
                "CICS command data-transfer operand not resolvable "
                "(best-effort v1: no fixed INTO/FROM attribute to key off)"
            )

        report.boundaries.append(
            Boundary(
                ref=ref("CICS", key),
                direction="BIDIRECTIONAL",
                record_names=record_names,
                unresolved=unresolved,
                response_fields=response_fields,
            )
        )

    def _classify_dli(
        self,
        statement: ExecImsStatement,
        ref: Any,
        index: ProgramLayoutIndex,
        report: BoundaryReport,
    ) -> None:
        # Same best-effort posture as CICS: arguments is a positional list
        # (PCB reference, I/O area, SSAs) with no fixed role per position.
        record_names: list[str] = []
        for argument in statement.arguments:
            operand = _dli_argument_operand(argument)
            display_name = self._resolve_display_name(operand, index)
            if display_name and display_name not in record_names:
                record_names.append(display_name)

        text = f"{statement.ims_command} {statement.ims_text}".strip()
        if text:
            key = self._unique_prefix(text, self._other_texts("DLI", text))
        else:
            key = statement.ims_command

        unresolved: list[str] = []
        if not record_names:
            unresolved.append(
                "DLI call argument not resolvable to a layout field "
                "(best-effort v1: positional arguments, no fixed role)"
            )

        report.boundaries.append(
            Boundary(
                ref=ref("DLI", key),
                direction="BIDIRECTIONAL",
                record_names=record_names,
                unresolved=unresolved,
            )
        )

    def _classify_accept(
        self,
        statement: IOAcceptStatement,
        ref: Any,
        index: ProgramLayoutIndex,
        report: BoundaryReport,
    ) -> None:
        # from_source keeps a format qualifier (`FROM DATE YYYYMMDD` ->
        # "DATE YYYYMMDD", `FROM DAY YYYYDDD`), so the source is its first
        # word; compared whole, those read as console input.
        source_words = (statement.from_source or "").upper().split()
        source = source_words[0] if source_words else ""
        if source in _NON_INTERACTIVE_ACCEPT_SOURCES:
            return  # not a boundary: resolved without touching stdin

        target = (statement.target or "").upper()
        if not target:
            report.unresolved.append("ACCEPT with no target captured")
            return

        if target == "OMITTED":
            # ACCEPT OMITTED: a real COBOL idiom -- waits for console input
            # (still a boundary: it blocks on stdin) but stores nothing, so
            # there is deliberately no field to resolve. Not a gap.
            report.boundaries.append(
                Boundary(ref=ref("ACCEPT", target), direction="IN")
            )
            return

        display_name = self._resolve_display_name(target, index)
        record_names = [display_name] if display_name else []
        gaps: list[str] = []
        if not display_name:
            if _is_table_item(target, index):
                gaps.append(
                    f"ACCEPT target {target} is a table element (OCCURS): "
                    "unsupported, no fixture generated for it"
                )
            else:
                gaps.append(f"ACCEPT target {target} not resolvable in layout index")
            report.unresolved.extend(gaps)

        report.boundaries.append(
            Boundary(
                ref=ref("ACCEPT", target),
                direction="IN",
                record_names=record_names,
                unresolved=gaps,
            )
        )


def _is_table_item(name: str, index: ProgramLayoutIndex) -> bool:
    """Whether *name* (subscript and qualifiers dropped) is a data item
    inside an ``OCCURS`` table -- which ``ProgramLayoutIndex.resolve`` never
    finds, so a host-variable array or ``ACCEPT TB(I)`` gets an explicit
    "unsupported" note rather than a bare "not resolvable"."""
    wanted = name.split("(")[0].split()[0].split(".")[-1].upper() if name else ""
    if not wanted:
        return False

    def walk(item: Any, in_table: bool) -> bool:
        in_table = in_table or getattr(item, "occurs_clause", None) is not None
        if in_table and str(getattr(item, "name", "")).upper() == wanted:
            return True
        return any(
            walk(child, in_table)
            for child in getattr(item, "children", [])
            if hasattr(child, "occurs_clause")
        )

    return any(walk(record, False) for record in index.records())


#: Recognized EXEC DLI command-level option keywords that take a
#: parenthesized operand (``INTO(WS-IO)``, ``SEGMENT((WS-SEG))``, ``PCB(1)``).
_DLI_OPTION_KEYWORDS = frozenset(
    {
        "AREA1",
        "AREA2",
        "AREA3",
        "AREA4",
        "AREA5",
        "AREA6",
        "AREA7",
        "CLASS",
        "CURRENT",
        "DESTINATION",
        "DIB",
        "FEEDBACK",
        "FEEDBACKLEN",
        "FIELDLENGTH",
        "FIRST",
        "FROM",
        "ID",
        "INTO",
        "KEYFEEDBACK",
        "KEYS",
        "LAST",
        "LENGTH",
        "LENGTH1",
        "LENGTH2",
        "LENGTH3",
        "LENGTH4",
        "LENGTH5",
        "LENGTH6",
        "LENGTH7",
        "LOCKCLASS",
        "LOCKED",
        "MODNAME",
        "MSG",
        "NODE",
        "NONVSAM",
        "OFFSET",
        "OPTIONS",
        "PARM",
        "PCB",
        "PSB",
        "QUALIFIED",
        "SEGMENT",
        "SEGLENGTH",
        "SET",
        "SETPARENT",
        "SETZERO",
        "STAT",
        "SYMB",
        "TOKEN",
        "UNQUALIFIED",
        "USING",
        "VARIABLE",
        "VSAM",
        "WHERE",
    }
)


def _dli_argument_operand(argument: str) -> str:
    """Extract the data-name operand from an ``EXEC DLI`` argument such as
    ``INTO(WS-IO)``, ``FROM(WS-IO)``, or ``SEGMENT((WS-SEG))``.

    Only recognized DLI option keywords are unwrapped; a subscripted positional
    reference like ``IO-AREA(IDX)`` preserves its base data-name ``IO-AREA``
    rather than unwrapping the subscript ``IDX``.
    """
    text = argument.strip()
    if "(" in text and text.endswith(")"):
        keyword, _, rest = text.partition("(")
        head = keyword.strip()
        if head.upper() in _DLI_OPTION_KEYWORDS:
            value = rest[:-1].strip()
            if value.startswith("(") and value.endswith(")"):
                value = value[1:-1].strip()
            return value
        if head:
            return head
    return text


__all__ = [
    "BoundaryRef",
    "CallArg",
    "Boundary",
    "BoundaryReport",
    "BoundaryInventoryAnalyzer",
]
