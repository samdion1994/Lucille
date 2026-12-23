"""Constraint extraction: what a program's branches require of boundary data.

Phase 4 of program-scoped test-data generation (the `gen-fixtures` initiative
-- see `design/cobol/plans/2026-08-02-program-data-generation-design.md`). Walks
IF/EVALUATE/SEARCH conditions and PERFORM UNTIL loop guards, and -- for every
operand that resolves (via Phase 1's `ProgramLayoutIndex`) to a field a
boundary actually feeds (per Phase 2's `BoundaryReport`) -- emits a
:class:`FieldConstraint` a later phase's solver can satisfy. A READ's
``AT END`` flag tested by an enclosing ``PERFORM UNTIL`` becomes a
:class:`SequenceConstraint` instead: the knob there is how many records get
read before EOF, not any single field's value.

Nothing is silently dropped: a condition this module cannot structurally
model lands in :attr:`ConstraintReport.unsupported` (or a
:class:`BranchConstraints`' own ``unsupported`` list) with a reason, mirroring
the posture Phases 1-3 already established.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from .._literals import is_quoted_literal, typed_literal_content, unquote_literal
from .._vocabulary import FIGURATIVE_CONSTANTS
from ..layout.fields import (
    FieldCategory,
    all_literal_operand,
    condition_values_exhaustive,
)
from ..models.ast_base import SourceLocation
from ..models.data_items import CobolDataItem, ConditionNameItem
from ..models.program import CobolDivision, CobolParagraph, CobolProgram
from ..models.statements.base import (
    ClauseAttr,
    CobolExpression,
    ConditionalExpression,
    LogicalExpression,
    iter_clause_bodies,
)
from ..models.statements.call import CallStatement
from ..models.statements.control import (
    EvaluateStatement,
    GoStatement,
    IfStatement,
    PerformStatement,
    SearchStatement,
    StopStatement,
)
from ..models.statements.data import (
    InitializeStatement,
    MoveStatement,
    SetStatement,
)
from ..models.statements.io import (
    IOOpenStatement,
    IOReadStatement,
    IORewriteStatement,
    IOStartStatement,
    IOWriteStatement,
)
from ..models.statements.misc import (
    ExitStatement,
    GobackStatement,
    NextSentenceStatement,
    ReturnStatement,
)
from ..models.walk import all_paragraphs, own_statements
from ._cics import cics_exit_kind, cics_identifier_options
from ._loop_entry import (
    first_test,
    initial_value,
    loop_tests,
    residual_test,
    times_operand,
    written_value,
)
from ._names import (
    RELAXED_IDENTIFIER_TOKEN_RE,
    bare_item_name,
    is_translator_function,
    strip_subscripts,
    strip_translator_arguments,
)
from .boundary_inventory import (
    BoundaryRef,
    BoundaryReport,
    _condition_field_names,
    _write_targets,
    call_argument_data_name,
)
from .context import ProgramContext
from .domains import Unsatisfiable, solve
from .field_constraint import FieldConstraint, character_digits

if TYPE_CHECKING:
    # Deferred: lucille.cobol.generators (reached via generators/__init__.py's
    # own import chain, e.g. program_fixtures.py genuinely constructs
    # ConstraintExtractor) imports this module back at runtime, so a
    # top-level import here would be circular -- the same shape as
    # boundary_inventory.py's own ProgramLayoutIndex import. Every use below
    # is a type annotation only; `from __future__ import annotations` keeps
    # it a lazy string at runtime.
    from ..layout.program import ProgramLayoutIndex, ResolvedField
    from .xref import XrefReport

logger = logging.getLogger(__name__)

# -- statement-walk discipline ------------------------------------------------
#
# Nested bodies come from the statement models' canonical
# `iter_clause_bodies()`. This module walks them itself (`_walk_list`)
# because it must also track each statement's *enclosing paragraph name* for
# `BranchConstraints.parent_proc` and the chain of branch arms above it, which
# `CobolProgram.get_all_statements()`'s flat traversal does not preserve.

# Relational operator strings _conditions.py's build_condition_expression()
# assigns to a ConditionalExpression -- see that module for the full mapping
# (=, EQUAL -> "EQUAL"; NOT EQUAL/NOT = / <> -> "NOT_EQUAL"; etc.).
_RELATIONAL_OPS: dict[str, str] = {
    "EQUAL": "eq",
    "NOT_EQUAL": "ne",
    "GREATER": "gt",
    "LESS": "lt",
    "GREATER_OR_EQUAL": "ge",
    "LESS_OR_EQUAL": "le",
}
_NEGATED_RELATIONAL: dict[str, str] = {
    "eq": "ne",
    "ne": "eq",
    "gt": "le",
    "le": "gt",
    "lt": "ge",
    "ge": "lt",
}
# A reversed comparison ("42 > WS-X" means WS-X < 42) flips direction but not
# equality -- eq/ne read the same regardless of which side names the field.
_FLIPPED_RELATIONAL: dict[str, str] = {
    "eq": "eq",
    "ne": "ne",
    "gt": "lt",
    "lt": "gt",
    "ge": "le",
    "le": "ge",
}
_CLASS_WORD_OPS: dict[str, str] = {
    "NUMERIC": "class_numeric",
    "ALPHABETIC": "class_alphabetic",
    "ALPHABETIC-UPPER": "class_alphabetic",
    "ALPHABETIC-LOWER": "class_alphabetic",
}
# Sign/zero class tests have a clean numeric-interval equivalent, so they are
# folded directly into the relational solver path rather than given their own
# domain-handling branch.
_SIGN_WORD_RELATIONAL: dict[str, tuple[str, str]] = {
    "POSITIVE": ("gt", "0"),
    "NEGATIVE": ("lt", "0"),
    "ZERO": ("eq", "0"),
    "ZEROS": ("eq", "0"),
    "ZEROES": ("eq", "0"),
}
_FIGURATIVE_NAMES = FIGURATIVE_CONSTANTS

# SEARCH ... WHEN conditions are stored as a single raw joined string (see
# SearchStatement.add_when_clause), not a structured expression tree; the
# EVALUATE parser's non-compound selectors (see evaluate_parser.py's
# _build_selector) are the same raw-text shape. This is a minimal
# relational-comparison parser shared by both, covering the same simple
# forms _conditions.py structurally recognises for IF/PERFORM.
_RELATIONAL_TEXT_RE = re.compile(
    r"^(.*?)\s*(NOT\s*=|<>|>=|<=|=|>|<)\s*(.*)$", re.IGNORECASE
)
# A logical connective in relational text, once quoted literals are masked
# (see _mask_quoted) so `= 'A AND B'` is not mistaken for one.
_LOGICAL_CONNECTIVE_RE = re.compile(r"(?:^|\s|\))(?:AND|OR)(?:\s|\(|$)", re.IGNORECASE)
_QUOTED_TEXT_RE = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"")


def _mask_quoted(text: str) -> str:
    """*text* with every quoted literal replaced by an empty one."""
    return _QUOTED_TEXT_RE.sub("''", text)


# ``[IS] [NOT] GREATER|LESS [THAN] [OR EQUAL [TO]]`` and ``[IS] [NOT]
# EQUAL[S] [TO]``: the word spellings of the relational operators.
_RELATIONAL_WORDS_RE = re.compile(
    r"(?<![A-Za-z0-9-])(?:IS\s+)?(NOT\s+)?"
    r"(?:(GREATER|LESS)(?:\s+THAN)?(\s+OR\s+EQUAL(?:\s+TO)?)?|EQUALS?(?:\s+TO)?)"
    r"(?![A-Za-z0-9-])",
    re.IGNORECASE,
)
_NEGATED_SYMBOL = {">": "<=", "<": ">=", ">=": "<", "<=": ">", "=": "<>"}


def _symbolize_relational_words(text: str) -> str:
    """*text* with word-form relational operators spelled as symbols.

    ``X GREATER THAN OR EQUAL TO 1`` becomes ``X >= 1``, so the symbol-only
    text parser below reads it -- and its ``OR`` is no longer mistaken for a
    logical connective. Quoted literals are left as they are.
    """

    def repl(match: re.Match[str]) -> str:
        negated, word, or_equal = match.groups()
        if word is None:
            symbol = "="
        else:
            symbol = ">" if word.upper() == "GREATER" else "<"
            if or_equal:
                symbol += "="
        return f" {_NEGATED_SYMBOL[symbol] if negated else symbol} "

    pieces: list[str] = []
    last = 0
    for quoted in _QUOTED_TEXT_RE.finditer(text):
        pieces.append(_RELATIONAL_WORDS_RE.sub(repl, text[last : quoted.start()]))
        pieces.append(quoted.group(0))
        last = quoted.end()
    pieces.append(_RELATIONAL_WORDS_RE.sub(repl, text[last:]))
    return re.sub(r"\s+", " ", "".join(pieces)).strip()


_RELATIONAL_TEXT_OP_CANON: dict[str, str] = {
    "=": "eq",
    "<>": "ne",
    ">=": "ge",
    "<=": "le",
    ">": "gt",
    "<": "lt",
}
_BARE_IDENTIFIER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]*$")
# A class or sign test in relational text: ``LK-ID IS NOT NUMERIC``.
_CLASS_TEXT_RE = re.compile(
    r"^([A-Za-z][A-Za-z0-9-]*)\s+(?:IS\s+)?(NOT\s+)?"
    r"(NUMERIC|ALPHABETIC(?:\s*-\s*(?:UPPER|LOWER))?|POSITIVE|NEGATIVE"
    r"|ZEROES|ZEROS|ZERO)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class CorrelationConstraint(FieldConstraint):
    """A comparison between two *rows* of one read sequence: `field` on
    row n against `source` on row n + `offset` (-1: the record before).

    ``IF F1-GUICHET = WS-PREV-GUICHET``, where the only write to
    `WS-PREV-GUICHET` is an unconditional ``MOVE F1-GUICHET TO
    WS-PREV-GUICHET`` later in the same paragraph, compares each record's
    `F1-GUICHET` with the previous record's: `carrier` names the
    working-storage item that holds the value from one record to the next
    (see `_Carriers`). `values` is empty: what the field is compared with is
    another row's value, which only the planner can pick
    (`ScenarioPlanner`, `PlannedScenario.row_witnesses`).
    """

    source: ResolvedField | None = None
    carrier: str = ""
    offset: int = -1

    def to_dict(self) -> dict[str, Any]:
        return {
            "field": self.field.spec.qualified_name,
            "op": self.op,
            "source": self.source.spec.qualified_name if self.source else None,
            "carrier": self.carrier,
            "offset": self.offset,
            "origin": self.origin,
        }

    def describe(self) -> str:
        source = self.source.spec.qualified_name if self.source else "?"
        symbol = {"eq": "=", "ne": "<>", "lt": "<", "le": "<=", "gt": ">"}.get(
            self.op, ">="
        )
        return (
            f"{self.field.spec.qualified_name} {symbol} the previous record's "
            f"{source} (carried in {self.carrier})"
        )


@dataclass(frozen=True)
class SequenceConstraint:
    """The EOF/loop-flag idiom: a READ boundary's sequence length is the knob.

    `length` is `None` in v1 -- "the flag pattern exists, so a scenario
    planner can request a specific record count" -- rather than a solved
    integer; picking a concrete length is Phase 5's job.
    """

    boundary: BoundaryRef
    length: int | None
    origin: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "boundary": {
                "category": self.boundary.category,
                "key": self.boundary.key,
            },
            "length": self.length,
            "origin": self.origin,
        }


@dataclass
class BranchConstraints:
    """Every arm's constraints for one IF/EVALUATE/SEARCH decision point.

    `branch_id` is deliberately *not* `ProgramFlowAnalyzer`'s own opaque
    sequential `BranchNode.node_id` (replicating that counter would couple
    this module to the exact traversal order `program_flow/scanner.py`
    happens to use). Instead it encodes the same join key that scanner.py's
    node really is keyed by in substance -- `(parent_proc, location)` -- as a
    self-contained string. The actual join a later phase should perform is on
    `(line, column)` alone, via the dedicated fields below, not by
    string-matching `branch_id` to `node_id` or comparing `parent_proc`
    text: `program_flow/scanner.py` uppercases its own `parent_proc`
    (`pname.upper()`) while this module preserves the source's original
    casing, so the two are not directly comparable strings even when they
    name the same paragraph.
    """

    branch_id: str
    parent_proc: str | None
    line: int | None
    column: int | None = None
    arms: dict[str, list[FieldConstraint]] = field(default_factory=dict)
    unsupported: list[str] = field(default_factory=list)
    #: The `(branch_id, arm_id)` chain -- outermost first -- whose arms must
    #: ALL be taken for this decision point to be reached at all. Empty for a
    #: branch at the top level of its paragraph.
    #:
    #: Without it a scenario targeting a nested arm pins only that arm's own
    #: conjuncts, leaving the enclosing condition to whatever the generator
    #: happened to produce -- so the scenario's own name can be a lie, which
    #: is exactly the "labels don't guarantee the data exercises that branch"
    #: problem. `ScenarioPlanner` joins on these pairs to accumulate the path
    #: condition; the ids match the arm keys registered in `arms` above, by
    #: construction (see `_nested_statement_lists`).
    enclosing: tuple[tuple[str, str], ...] = ()
    #: Arm ids registered in `arms` with an EMPTY conjunct list because their
    #: real precondition could not be modeled -- not because the arm is
    #: unconditional -- mapped to the reason. Today: a `WHEN_OTHER` whose
    #: negation of the earlier arms does not fit the vocabulary, and every
    #: SEARCH `AT_END` ("the table search found nothing" is not a field
    #: constraint). The arm stays in `arms` so a nested branch has an
    #: enclosing arm to join to (`path_gaps`), but a consumer must not solve
    #: its `[]` as "anything goes": that targets the arm with data that runs
    #: an earlier WHEN instead (#509). An unconditional empty arm (`WHEN
    #: OTHER` with no earlier WHEN at all) is NOT listed here.
    unmodeled_arms: dict[str, str] = field(default_factory=dict)
    #: Arm id -> its conjuncts that compare two records of one read
    #: sequence (`CorrelationConstraint`), kept apart from `arms` so a
    #: consumer that solves one row at a time never sees them as field
    #: constraints. An arm listed here is never unconditional, even when its
    #: `arms` entry is empty.
    correlations: dict[str, list[CorrelationConstraint]] = field(default_factory=dict)
    #: Arm ids whose statements end the run or a loop: a STOP RUN / GOBACK,
    #: or a write to a data item a `PERFORM ... UNTIL` tests (`SET WS-EOF TO
    #: TRUE` after a priming read found nothing). Data reaching such an arm
    #: stops what comes after it, so a planner must not merge it with an arm
    #: elsewhere into one scenario: the merged case ran the ending arm and
    #: never the other while it was reported verified (bug hunt 2026-11-05).
    ending_arms: frozenset[str] = frozenset()
    #: OR-split arm id (``THEN#2``, ``WHEN_3#2``) -> how many of its leading
    #: `arms` conjuncts are the disjunct itself; the rest negate the other
    #: disjuncts and earlier WHENs (#834). The scenario is named for the
    #: disjunct alone.
    disjunct_lengths: dict[str, int] = field(default_factory=dict)
    #: The `ConstraintReport.loop_entries` ids, outermost first, of the
    #: inline loops this decision sits in that may run zero times: it is
    #: reached only when each of them runs its body (#534).
    loops: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        extra: dict[str, Any] = {}
        if self.loops:
            extra["loops"] = list(self.loops)
        if self.correlations:
            extra["correlations"] = {
                arm: [c.to_dict() for c in constraints]
                for arm, constraints in self.correlations.items()
            }
        return {
            **extra,
            "branch_id": self.branch_id,
            "parent_proc": self.parent_proc,
            "line": self.line,
            "column": self.column,
            "enclosing": [list(pair) for pair in self.enclosing],
            "arms": {
                arm: [c.to_dict() for c in constraints]
                for arm, constraints in self.arms.items()
            },
            "unsupported": list(self.unsupported),
            "unmodeled_arms": dict(self.unmodeled_arms),
        }


@dataclass(frozen=True)
class TransferSite:
    """One out-of-line ``PERFORM p`` or ``GO TO p``, with the branch arms
    that must be taken for it to run (#310).

    `BranchConstraints.enclosing` only reaches the top of its own paragraph;
    a branch in a paragraph that another paragraph PERFORMs from inside an IF
    arm is reached only when that arm is taken too. `ScenarioPlanner` joins a
    branch's paragraph to the sites that transfer control to it to fold
    those arms into the scenario's path condition.
    """

    paragraph: str
    target: str
    kind: str  # "PERFORM" | "GOTO" | "GOTO_DEPENDING"
    enclosing: tuple[tuple[str, str], ...] = ()
    line: int | None = None
    #: `BranchConstraints.loops` for the transfer, then the PERFORM itself
    #: when it is a loop that may run its range zero times.
    loops: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        extra: dict[str, Any] = {"loops": list(self.loops)} if self.loops else {}
        return {
            "paragraph": self.paragraph,
            "target": self.target,
            "kind": self.kind,
            "enclosing": [list(pair) for pair in self.enclosing],
            "line": self.line,
            **extra,
        }


#: A file statement's handler clauses that nest another statement: the
#: nested one runs only when the outer statement takes that clause.
_HANDLER_CLAUSES = (
    ClauseAttr.INVALID_KEY,
    ClauseAttr.NOT_INVALID_KEY,
    ClauseAttr.AT_END,
    ClauseAttr.NOT_AT_END,
)


@dataclass(frozen=True)
class StatementSite:
    """Where one boundary statement sits (keyed by its line in
    `ConstraintReport.statement_sites`): its paragraph, the branch arms
    enclosing it there (`BranchConstraints.enclosing`'s shape), and the
    handler clauses of other statements it is nested in, outermost first,
    as ``(outer statement line, clause)`` with the clause one of
    ``INVALID_KEY``, ``NOT_INVALID_KEY``, ``AT_END``, ``NOT_AT_END``.

    The planner's status families read it to pin the path to the statement
    they fail: a READ that runs only for one transaction code, or a WRITE
    that runs only in another READ's INVALID KEY clause."""

    paragraph: str
    enclosing: tuple[tuple[str, str], ...] = ()
    handlers: tuple[tuple[int, str], ...] = ()
    #: A statement that can return FILE STATUS "02" (another record has the
    #: same alternate key): a READ by ``KEY IS`` an ALTERNATE RECORD KEY WITH
    #: DUPLICATES, a sequential READ whose key of reference is such a key
    #: (`_KeyOfReference`), and a WRITE / REWRITE of a file that has one. A
    #: READ by the prime key never can.
    duplicate_key: bool = False
    #: The organization of the one file the statement acts on (READ, WRITE,
    #: REWRITE, DELETE, START): ``INDEXED``, ``RELATIVE`` or ``SEQUENTIAL``
    #: (also LINE SEQUENTIAL, and a SELECT with no ORGANIZATION clause and
    #: no key). ``None`` when the file's SELECT is not in the program.
    organization: str | None = None
    #: OPEN only: ``(file, mode)`` of each file it opens, uppercased, the
    #: mode one of ``INPUT``, ``OUTPUT``, ``I-O``, ``EXTEND``.
    open_modes: tuple[tuple[str, str], ...] = ()
    #: `BranchConstraints.loops` for the statement.
    loops: tuple[str, ...] = ()
    #: EXEC SQL only: a SELECT INTO whose list is only aggregates (COUNT,
    #: SUM, AVG, MIN, MAX) with no GROUP BY, which Db2 answers with one row
    #: even on an empty table, never SQLCODE +100.
    always_one_row: bool = False

    def to_dict(self) -> dict[str, Any]:
        extra: dict[str, Any] = {"loops": list(self.loops)} if self.loops else {}
        return {
            "paragraph": self.paragraph,
            "enclosing": [list(pair) for pair in self.enclosing],
            "handlers": [list(pair) for pair in self.handlers],
            "duplicate_key": self.duplicate_key,
            "organization": self.organization,
            "open_modes": [list(pair) for pair in self.open_modes],
            **extra,
        }


@dataclass
class ConstraintReport:
    branches: list[BranchConstraints] = field(default_factory=list)
    sequence_constraints: list[SequenceConstraint] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    transfer_sites: list[TransferSite] = field(default_factory=list)
    #: Uppercased data-name -> the two-character codes the program tests it
    #: against (``IF WS-FS = '23'``, an 88 under it, ``EVALUATE WS-FS WHEN
    #: '02'``), sorted. Read for FILE STATUS fields by the planner's
    #: file-status family; never a branch constraint (a status field is
    #: set by the file operation, not by data).
    status_tests: dict[str, list[str]] = field(default_factory=dict)
    #: Boundary statement line -> its `StatementSite`.
    statement_sites: dict[int, StatementSite] = field(default_factory=dict)
    #: One entry per PERFORM loop that tests before each pass and may run
    #: its body zero times (#534), in source order, keyed by its
    #: `branch_id`: the negated first test as the `LOOP_ENTRY_ARM` arm
    #: (OR-split like an IF's), or no arms and the reason in `unsupported`
    #: when that test is not modeled or is already met before the loop.
    #: A loop the data the program starts with always enters has none.
    loop_entries: list[BranchConstraints] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        extra: dict[str, Any] = {}
        if self.loop_entries:
            extra["loop_entries"] = [e.to_dict() for e in self.loop_entries]
        return {
            **extra,
            "branches": [b.to_dict() for b in self.branches],
            "sequence_constraints": [s.to_dict() for s in self.sequence_constraints],
            "unsupported": list(self.unsupported),
            "transfer_sites": [t.to_dict() for t in self.transfer_sites],
            "status_tests": {k: list(v) for k, v in self.status_tests.items()},
            "statement_sites": {
                str(line): site.to_dict()
                for line, site in sorted(self.statement_sites.items())
            },
        }


class ConstraintExtractor:
    """Extracts branch/loop constraints from a program's PROCEDURE DIVISION.

    ``extract(ast, index, boundary_report)`` -- `index` is the Phase 1
    :class:`ProgramLayoutIndex` built for the *same* program; `boundary_report`
    is Phase 2's :class:`BoundaryReport` for the same program, consulted for
    two things: which fields are "fed by a boundary" at all (an IF on a purely
    internal working variable is out of scope, not a gap), and which READ
    boundary a PERFORM UNTIL's EOF flag belongs to.
    """

    def extract(
        self,
        ast: CobolProgram | ProgramContext,
        index: ProgramLayoutIndex,
        boundary_report: BoundaryReport,
        *,
        extra_fed_names: Iterable[str] = (),
    ) -> ConstraintReport:
        """``extra_fed_names`` -- data names to treat as boundary-fed on top
        of what ``boundary_report`` feeds: a subprogram's own PROCEDURE
        DIVISION USING parameters, which its caller supplies
        (``ProgramFixtureGenerator(entry_parameters=True)``).

        *ast* may be a :class:`~.context.ProgramContext`, whose
        cross-reference is then shared with the caller."""
        ctx = ProgramContext.of(ast)
        ast = ctx.ast
        report = ConstraintReport()
        procedure = ast.get_division("PROCEDURE")
        if procedure is None:
            return report

        fed_names = _boundary_fed_names(boundary_report)
        fed_names.update(name.upper() for name in extra_fed_names)
        index.named_constants = _named_constants(ctx, index)
        report.status_tests = _status_tests(ast, procedure, index)
        eof_flags = _collect_eof_flags(ast)
        carriers = _Carriers(ctx, procedure, index, fed_names)
        carriers.sql_lines = {
            b.ref.line
            for b in boundary_report.boundaries
            if b.ref.category == "SQL" and b.ref.line
        }
        carriers.cics_responses = _cics_response_lines(boundary_report, index)
        loops = _LoopEntries(carriers, procedure, index, fed_names)

        status_guard = _StatusGuards(boundary_report, index)
        derived = _DerivedFlags(procedure, index, fed_names)
        for paragraph_name, statement, enclosing in _walk_statements(
            procedure, guards=True, transparent=status_guard.passes_on_success
        ):
            loops.note(paragraph_name, statement, enclosing)
            _record_transfer_site(
                statement,
                paragraph_name,
                enclosing,
                report,
                loops.site_loops(statement),
            )
            before = len(report.branches)
            if isinstance(statement, IfStatement) and statement.condition is not None:
                self._extract_if(
                    statement,
                    paragraph_name,
                    index,
                    fed_names,
                    report,
                    enclosing,
                    carriers,
                    derived,
                )
            elif isinstance(statement, EvaluateStatement):
                self._extract_evaluate(
                    statement,
                    paragraph_name,
                    index,
                    fed_names,
                    report,
                    enclosing,
                    carriers,
                )
            elif isinstance(statement, SearchStatement):
                self._extract_search(
                    statement, paragraph_name, index, fed_names, report, enclosing
                )
            elif (
                isinstance(statement, PerformStatement)
                and statement.perform_type == "UNTIL"
                and statement.until_condition is not None
            ):
                self._extract_perform_until(
                    statement,
                    paragraph_name,
                    index,
                    fed_names,
                    eof_flags,
                    boundary_report,
                    report,
                )
            for branch in report.branches[before:]:
                branch.loops = loops.loops_of(statement)
        report.statement_sites = _statement_sites(
            procedure, boundary_report, index, loops.loops_of
        )
        report.loop_entries = loops.entries()
        _tag_cics_responses(report.branches, carriers, index)
        _roll_up_branch_gaps(report)
        _mark_ending_arms(report, procedure, index)
        return report

    # -- IF ---------------------------------------------------------------

    @staticmethod
    def _extract_if(
        statement: IfStatement,
        paragraph_name: str,
        index: ProgramLayoutIndex,
        fed_names: set[str],
        report: ConstraintReport,
        enclosing: tuple[tuple[str, str], ...] = (),
        carriers: _Carriers | None = None,
        derived: _DerivedFlags | None = None,
    ) -> None:
        branch_id = _branch_id(paragraph_name, statement.location)
        line = statement.location.line if statement.location else None
        column = statement.location.column if statement.location else None
        arms: dict[str, list[FieldConstraint]] = {}
        correlations: dict[str, list[CorrelationConstraint]] = {}
        condition: Any = statement.condition
        negated = False
        rewritten = derived.rewrite(condition) if derived is not None else None
        if rewritten is not None:
            # A guard on a program flag: the condition that sets the flag.
            condition, negated = rewritten
        unsupported: list[str] = []
        site = (
            _CarrierSite(carriers, paragraph_name, line or 0, enclosing)
            if carriers is not None
            else None
        )

        then_variants = _extract_expr(
            condition,
            negated,
            index,
            fed_names,
            f"IF@{line}",
            unsupported,
            site,
        )
        disjunct_lengths: dict[str, int] = {}
        _record_disjunct_lengths(disjunct_lengths, "THEN", then_variants)
        then_variants = _isolate_disjuncts(then_variants, f"IF@{line}", unsupported)
        _register_variants(arms, "THEN", then_variants, correlations)

        else_variants = _extract_expr(
            condition,
            not negated,
            index,
            fed_names,
            f"IF@{line}/ELSE",
            unsupported,
            site,
        )
        _record_disjunct_lengths(disjunct_lengths, "ELSE", else_variants)
        else_variants = _isolate_disjuncts(
            else_variants, f"IF@{line}/ELSE", unsupported
        )
        _register_variants(arms, "ELSE", else_variants, correlations)

        if arms or unsupported:
            report.branches.append(
                BranchConstraints(
                    branch_id=branch_id,
                    parent_proc=paragraph_name,
                    line=line,
                    column=column,
                    arms=arms,
                    unsupported=unsupported,
                    enclosing=enclosing,
                    correlations=correlations,
                    disjunct_lengths=disjunct_lengths,
                )
            )

    # -- EVALUATE -----------------------------------------------------------

    @staticmethod
    def _extract_evaluate_group(
        group: Sequence[Any],
        subject: Any,
        is_true_form: bool,
        index: ProgramLayoutIndex,
        fed_names: set[str],
        origin: str,
        unsupported: list[str],
        site: _CarrierSite | None,
    ) -> list[list[FieldConstraint]] | None:
        variants: list[list[FieldConstraint]] = []
        for member in group:
            compound = (
                _evaluate_compound_variants(
                    member, index, fed_names, origin, unsupported, site
                )
                if is_true_form
                else None
            )
            if compound is not None:
                if not compound:
                    return None
                variants.extend(compound)
                continue
            constraints = _extract_evaluate_selector(
                member.selectors,
                subject,
                is_true_form,
                index,
                fed_names,
                origin,
                unsupported,
                site,
            )
            if constraints is None:
                return None
            variants.append(constraints)
        return variants or None

    @staticmethod
    def _extract_evaluate_default(
        own_arms: dict[str, list[FieldConstraint]],
        any_when_unsupported: bool,
        other_origin: str,
        arms: dict[str, list[FieldConstraint]],
        unsupported: list[str],
        unmodeled_arms: dict[str, str],
    ) -> None:
        if any_when_unsupported:
            # Left out of `arms`, exactly like the unsupported WHEN it
            # follows: the planner then reports it missed for that
            # sibling's own reason (`WHEN#1: field not boundary-fed:
            # WS-MODE`) -- not as an unmodeled arm that fails --strict
            # while the WHENs it shares a cause with do not.
            unsupported.append(
                f"{other_origin}: not modeled -- a prior WHEN arm was "
                "itself unsupported"
            )
            return
        tried: list[str] = []
        negation = _negate_prior_arms(own_arms, other_origin, tried)
        if negation is None:
            # Not one not_in_set: still, NOT(each arm) conjoined, one
            # conjunct negated per arm (`WHEN 0 THRU 17 / WHEN 18
            # THRU 64 / WHEN OTHER` is > 64), when every arm has one.
            fallback: list[str] = []
            conjoined = _negate_earlier_whens(own_arms, False, other_origin, fallback)
            if not fallback:
                negation = conjoined
            else:
                unsupported.extend(tried)
        if negation is None:
            arms["WHEN_OTHER"] = []
            unmodeled_arms["WHEN_OTHER"] = unsupported[-1]
        else:
            arms["WHEN_OTHER"] = negation

    @staticmethod
    def _extract_evaluate(
        statement: EvaluateStatement,
        paragraph_name: str,
        index: ProgramLayoutIndex,
        fed_names: set[str],
        report: ConstraintReport,
        enclosing: tuple[tuple[str, str], ...] = (),
        carriers: _Carriers | None = None,
    ) -> None:
        branch_id = _branch_id(paragraph_name, statement.location)
        line = statement.location.line if statement.location else None
        column = statement.location.column if statement.location else None
        arms: dict[str, list[FieldConstraint]] = {}
        unsupported: list[str] = []
        # Where the EVALUATE sits, so a subject or WHEN comparison on a
        # CALL's RETURN-CODE (or a field MOVEd from it) is fed by the CALL
        # mock, as for IF (#839).
        site = (
            _CarrierSite(carriers, paragraph_name, line or 0, enclosing)
            if carriers is not None
            else None
        )

        if len(statement.subjects) != 1:
            unsupported.append("multi-subject EVALUATE (ALSO) not supported in v1")
            report.branches.append(
                BranchConstraints(
                    branch_id=branch_id,
                    parent_proc=paragraph_name,
                    line=line,
                    column=column,
                    arms=arms,
                    unsupported=unsupported,
                    enclosing=enclosing,
                )
            )
            return

        subject = statement.subjects[0]
        is_true_form = isinstance(subject, str) and subject.strip().upper() == "TRUE"

        any_when_unsupported = False
        disjunct_lengths: dict[str, int] = {}
        # Each WHEN arm's own selector constraints, before the earlier arms'
        # negations are conjoined -- what WHEN OTHER and later arms negate.
        own_arms: dict[str, list[FieldConstraint]] = {}
        # Stacked WHENs (``WHEN 'A' WHEN 'B' stmt``) are one arm, numbered
        # by group; each phrase of a stack is an OR-split disjunct of it
        # (``WHEN_1#1`` / ``WHEN_1#2``), a scenario of its own as for IF.
        for idx, group in enumerate(statement.when_groups(), start=1):
            arm_id = f"WHEN_{idx}"
            origin = f"EVALUATE@{line}/WHEN#{idx}"
            variants = ConstraintExtractor._extract_evaluate_group(
                group,
                subject,
                is_true_form,
                index,
                fed_names,
                origin,
                unsupported,
                site,
            )
            if variants is not None:
                # EVALUATE is first-match: WHEN_n runs only when every earlier
                # WHEN failed, so its data must also falsify each of them. A
                # witness solved from WHEN_n's own selector alone could land in
                # an earlier arm (``WHEN A > 50 / WHEN A > 10`` witnessing 55
                # for the second) and the scenario named for WHEN_n would never
                # reach it.
                _register_variants(
                    arms,
                    arm_id,
                    [
                        variant
                        + _negate_earlier_whens(
                            own_arms, any_when_unsupported, origin, unsupported, variant
                        )
                        for variant in _isolate_disjuncts(variants, origin, unsupported)
                    ],
                )
                _register_variants(own_arms, arm_id, variants)
                _record_disjunct_lengths(disjunct_lengths, arm_id, variants)
            else:
                any_when_unsupported = True

        unmodeled_arms: dict[str, str] = {}
        if statement.default_when is not None:
            ConstraintExtractor._extract_evaluate_default(
                own_arms,
                any_when_unsupported,
                f"EVALUATE@{line}/WHEN_OTHER",
                arms,
                unsupported,
                unmodeled_arms,
            )

        if arms or unsupported:
            report.branches.append(
                BranchConstraints(
                    branch_id=branch_id,
                    parent_proc=paragraph_name,
                    line=line,
                    column=column,
                    arms=arms,
                    unsupported=unsupported,
                    enclosing=enclosing,
                    unmodeled_arms=unmodeled_arms,
                    disjunct_lengths=disjunct_lengths,
                )
            )

    # -- SEARCH ---------------------------------------------------------------

    @staticmethod
    def _extract_search(
        statement: SearchStatement,
        paragraph_name: str,
        index: ProgramLayoutIndex,
        fed_names: set[str],
        report: ConstraintReport,
        enclosing: tuple[tuple[str, str], ...] = (),
    ) -> None:
        branch_id = _branch_id(paragraph_name, statement.location)
        line = statement.location.line if statement.location else None
        column = statement.location.column if statement.location else None
        arms: dict[str, list[FieldConstraint]] = {}
        unsupported: list[str] = []

        for idx, when_dict in enumerate(statement.when_clauses, start=1):
            arm_id = f"WHEN_{idx}"
            origin = f"SEARCH@{line}/WHEN#{idx}"
            # The structural tree (see search_parser._condition_tree) is
            # the only form in which a compound WHEN is several comparisons:
            # the raw text, split on its first operator, turned
            # `A = 'K1' AND B = 'Z'` into one equality against the literal
            # "K1' AND B = 'Z". The text path stays for SEARCH nodes built
            # without a tree.
            tree = when_dict.get("condition_tree")
            if tree is not None:
                _register_variants(
                    arms,
                    arm_id,
                    _extract_expr(tree, False, index, fed_names, origin, unsupported),
                )
                continue
            constraint = _parse_relational_text(
                when_dict.get("condition", ""), index, fed_names, origin, unsupported
            )
            if constraint is not None:
                arms[arm_id] = [constraint]

        unmodeled_arms: dict[str, str] = {}
        if statement.at_end_clause:
            arms["AT_END"] = []
            unmodeled_arms["AT_END"] = (
                f"SEARCH@{line}/AT_END: not modeled -- 'the search found no "
                "matching entry' depends on the table's contents, not on a "
                "field constraint"
            )

        if arms or unsupported:
            report.branches.append(
                BranchConstraints(
                    branch_id=branch_id,
                    parent_proc=paragraph_name,
                    line=line,
                    column=column,
                    arms=arms,
                    unsupported=unsupported,
                    enclosing=enclosing,
                    unmodeled_arms=unmodeled_arms,
                )
            )

    # -- PERFORM UNTIL --------------------------------------------------------

    @staticmethod
    def _extract_perform_until(
        statement: PerformStatement,
        paragraph_name: str,
        index: ProgramLayoutIndex,
        fed_names: set[str],
        eof_flags: dict[str, list[str | None]],
        boundary_report: BoundaryReport,
        report: ConstraintReport,
    ) -> None:
        line = statement.location.line if statement.location else None
        origin = f"PERFORM-UNTIL@{line}"

        # PerformStatement.until_condition is always the historical
        # CobolExpression("CONDITION") wrapper carrying the raw joined
        # string in .operands -- the real ConditionalExpression/
        # LogicalExpression tree (when the shared _conditions.py machinery
        # could build one) lives on its .condition_tree attribute (M12; see
        # perform_parser.py's _make_until_condition_expression).
        condition_tree = (
            statement.until_condition.condition_tree
            if statement.until_condition
            else None
        )

        for name in _condition_field_names(condition_tree):
            hits = eof_flags.get(name.upper())
            if not hits:
                continue
            ref = _find_read_boundary_ref(boundary_report, hits[0])
            if ref is not None:
                report.sequence_constraints.append(
                    SequenceConstraint(boundary=ref, length=None, origin=origin)
                )
                return

        if condition_tree is None:
            if statement.until_condition and statement.until_condition.operands:
                report.unsupported.append(
                    f"{origin}: condition has no structural decomposition available"
                )
            return

        local_unsupported: list[str] = []
        variants = _extract_expr(
            condition_tree,
            False,
            index,
            fed_names,
            origin,
            local_unsupported,
        )
        if variants:
            report.unsupported.append(
                f"{origin}: condition touches a boundary-fed field but matches no "
                "recognized EOF/loop-flag pattern; not modeled as a sequence "
                "constraint in v1"
            )
            return

        # A pure internal counter (`PERFORM UNTIL I > 10`) is out of scope,
        # not a gap -- only surface reasons that are not just "nothing here
        # touches a boundary".
        out_of_scope_markers = ("field not boundary-fed", "unresolvable operand")
        genuine_gaps = [
            reason
            for reason in local_unsupported
            if not any(marker in reason for marker in out_of_scope_markers)
        ]
        report.unsupported.extend(genuine_gaps)


def _roll_up_branch_gaps(report: ConstraintReport) -> None:
    """Copy every branch-level gap into the report-level ``unsupported`` list.

    :attr:`ConstraintReport.unsupported` is documented -- here, in
    ``.okf/analysis/fixtures-support.md`` and in the public examples -- as the place gaps are never
    silently dropped.  It used to hold only the gaps appended to it directly
    (the PERFORM UNTIL paths), while everything a *branch* could not model
    lived on :attr:`BranchConstraints.unsupported` and nowhere else.  A
    caller following the documented API therefore saw a clean list for a
    program with unmodelled branches, which is the one thing this field
    exists to prevent.

    Branch entries stay on their branch as well: a caller that wants to know
    *which* decision point a gap belongs to still needs them there.  Ordering
    is source order (branches are appended as they are walked) after whatever
    was reported program-level, and duplicates are collapsed so a reason
    reported by several arms of one branch is listed once.
    """
    seen = set(report.unsupported)
    for branch in report.branches:
        for reason in branch.unsupported:
            if reason not in seen:
                seen.add(reason)
                report.unsupported.append(reason)


# -- expression-tree walk (IF / PERFORM UNTIL) --------------------------------


def _extract_expr(
    expr: CobolExpression | None,
    negate: bool,
    index: ProgramLayoutIndex,
    fed_names: set[str],
    origin: str,
    unsupported: list[str],
    site: _CarrierSite | None = None,
) -> list[list[FieldConstraint]]:
    """Recursively extract *expr* into a list of AND-conjunct variants.

    More than one variant means an OR was present (or an AND was negated via
    De Morgan into one) -- each variant is independently satisfiable and
    becomes its own arm via :func:`_register_variants`. A conjunction
    (AND, or a negated OR) drops the *whole* variant if either side fails --
    keeping only the extractable side would widen the modeled domain past
    what the source actually requires. A disjunction (OR, or a negated AND)
    safely keeps whichever side(s) did extract -- narrowing to fewer
    alternatives than the true condition is still sound for witness
    generation, just incomplete.
    """
    if expr is None:
        unsupported.append(f"{origin}: missing condition expression")
        return []

    if isinstance(expr, LogicalExpression):
        if expr.operator == "NOT":
            # The parser's unary wrapper (see LogicalExpression): what it
            # builds for a negation it cannot fold into the operand itself --
            # `NOT FLAG-ON`, `NOT (A = 1 AND B = 2)`. The negated condition is
            # `left_condition`; negating it is just flipping `negate` for the
            # subtree, which De Morgan then carries through any AND/OR below.
            # Rejecting it left the commonest negated-88 idiom (`IF NOT
            # EOF-REACHED`) with both arms unmodeled.
            return _extract_expr(
                expr.left_condition,
                not negate,
                index,
                fed_names,
                origin,
                unsupported,
                site,
            )
        if expr.operator not in ("AND", "OR"):
            unsupported.append(
                f"{origin}: unsupported logical operator: {expr.operator}"
            )
            return []
        is_conjunction = (expr.operator == "AND") != negate
        left = _extract_expr(
            expr.left_condition, negate, index, fed_names, origin, unsupported, site
        )
        right = _extract_expr(
            expr.right_condition, negate, index, fed_names, origin, unsupported, site
        )
        if is_conjunction:
            if not left or not right:
                return []
            return [
                left_variant + right_variant
                for left_variant in left
                for right_variant in right
            ]
        return left + right

    if isinstance(expr, ConditionalExpression):
        constraint = _extract_comparison(
            expr, negate, index, fed_names, origin, unsupported, site
        )
        return [[constraint]] if constraint is not None else []

    unsupported.append(f"{origin}: unsupported expression node: {type(expr).__name__}")
    return []


def _register_variants(
    arms: dict[str, list[FieldConstraint]],
    base_arm_id: str,
    variants: list[list[FieldConstraint]],
    correlations: dict[str, list[CorrelationConstraint]] | None = None,
) -> None:
    """Register each variant as an arm; a `CorrelationConstraint` conjunct
    goes to *correlations* under the same arm id (only `_extract_if` builds
    them, and it always passes the dict)."""
    if not variants:
        return
    ids = (
        [base_arm_id]
        if len(variants) == 1
        else [f"{base_arm_id}#{i}" for i in range(1, len(variants) + 1)]
    )
    for arm_id, variant in zip(ids, variants, strict=True):
        arms[arm_id] = [c for c in variant if not isinstance(c, CorrelationConstraint)]
        linked = [c for c in variant if isinstance(c, CorrelationConstraint)]
        if linked and correlations is not None:
            correlations[arm_id] = linked


def _extract_comparison(
    expr: ConditionalExpression,
    negate: bool,
    index: ProgramLayoutIndex,
    fed_names: set[str],
    origin: str,
    unsupported: list[str],
    site: _CarrierSite | None = None,
) -> FieldConstraint | None:
    op_name = expr.operator
    if op_name in _RELATIONAL_OPS:
        op = _RELATIONAL_OPS[op_name]
        if negate:
            op = _NEGATED_RELATIONAL[op]
        left = expr.left_operand if isinstance(expr.left_operand, str) else None
        right = expr.right_operand if isinstance(expr.right_operand, str) else None
        if left is None:
            unsupported.append(f"{origin}: comparison operand is not a plain value")
            return None
        return _build_relational_constraint(
            left.strip(),
            op,
            (right or "").strip(),
            index,
            fed_names,
            origin,
            unsupported,
            site=site,
        )

    if op_name == "CONDITION_NAME":
        name = expr.left_operand if isinstance(expr.left_operand, str) else ""
        return _extract_condition_name_value(
            name, negate, index, fed_names, origin, unsupported
        )

    if op_name.startswith("IS NOT "):
        return _extract_class_or_sign(
            expr,
            op_name[len("IS NOT ") :],
            True,
            negate,
            index,
            fed_names,
            origin,
            unsupported,
        )
    if op_name.startswith("IS "):
        return _extract_class_or_sign(
            expr,
            op_name[len("IS ") :],
            False,
            negate,
            index,
            fed_names,
            origin,
            unsupported,
        )

    raw = expr.get_metadata("raw_condition")
    unsupported.append(f"{origin}: unparseable condition text: {raw or op_name}")
    return None


def _extract_class_or_sign(
    expr: ConditionalExpression,
    class_word: str,
    is_not: bool,
    negate: bool,
    index: ProgramLayoutIndex,
    fed_names: set[str],
    origin: str,
    unsupported: list[str],
) -> FieldConstraint | None:
    name = expr.left_operand if isinstance(expr.left_operand, str) else ""
    return _class_or_sign_constraint(
        name, class_word, negate != is_not, index, fed_names, origin, unsupported
    )


def _class_or_sign_constraint(
    name: str,
    class_word: str,
    effective_negate: bool,
    index: ProgramLayoutIndex,
    fed_names: set[str],
    origin: str,
    unsupported: list[str],
) -> FieldConstraint | None:
    """``name [NOT] <class or sign word>`` as one constraint, or None."""
    if not name.strip():
        unsupported.append(f"{origin}: class/sign condition missing operand")
        return None
    if class_word == "OMITTED":
        # Decided by the caller's argument list, not by any data value.
        unsupported.append(
            f"{origin}: OMITTED test depends on the caller's argument list, "
            f"not on data: {name.strip()}"
        )
        return None
    resolved = index.resolve(name.strip())
    if resolved is None:
        unsupported.append(f"{origin}: unresolvable operand: {name}")
        return None
    if not _is_boundary_fed(resolved, fed_names):
        unsupported.append(
            f"{origin}: field not boundary-fed: {resolved.spec.qualified_name}"
        )
        return None

    if class_word in _SIGN_WORD_RELATIONAL:
        op, zero = _SIGN_WORD_RELATIONAL[class_word]
        if effective_negate:
            op = _NEGATED_RELATIONAL[op]
        return FieldConstraint(resolved, op, (zero,), origin, negated=False)
    if class_word in _CLASS_WORD_OPS:
        return FieldConstraint(
            resolved,
            _CLASS_WORD_OPS[class_word],
            (class_word,),
            origin,
            negated=effective_negate,
        )

    if class_word in ("DBCS", "KANJI"):
        unsupported.append(
            f"{origin}: unsupported class condition: {class_word} "
            "(DBCS/KANJI double-byte tests are out of v1 scope)"
        )
        return None
    unsupported.append(
        f"{origin}: user-defined class condition (SPECIAL-NAMES CLASS) not "
        f"supported in v1: {class_word}"
    )
    return None


def _negate_constraint(constraint: FieldConstraint) -> FieldConstraint | None:
    """The single constraint meaning NOT `constraint`, or ``None``."""
    op = constraint.op
    if op in _NEGATED_RELATIONAL:
        new_op, negated = _NEGATED_RELATIONAL[op], constraint.negated
    elif op == "in_set" and constraint.exhaustive and not constraint.negated:
        new_op, negated = "not_in_set", False
    elif op == "not_in_set" and not constraint.negated:
        new_op, negated = "in_set", False
    elif op in ("class_numeric", "class_alphabetic", "figurative"):
        new_op, negated = op, not constraint.negated
    else:
        return None
    return FieldConstraint(
        constraint.field,
        new_op,
        constraint.values,
        constraint.origin,
        negated,
        quoted=constraint.quoted,
    )


def _negate_earlier_whens(
    arms: dict[str, list[FieldConstraint]],
    any_earlier_unsupported: bool,
    origin: str,
    unsupported: list[str],
    own: list[FieldConstraint] | None = None,
) -> list[FieldConstraint]:
    """The conjunction NOT(WHEN_1) AND ... AND NOT(WHEN_n-1), as far as it goes.

    A single-conjunct earlier arm negates into one FieldConstraint. NOT(a AND
    b) is a disjunction the vocabulary cannot express, but either disjunct
    implies it: the negation of one conjunct on a field this arm's own
    selector (`own`) does not test is used, so `WHEN TYPE-R AND AGE < 18 /
    WHEN TYPE-R` gives the second arm AGE >= 18 instead of leaving AGE to
    chance (the generated minor ran the first arm while the case was
    reported verified). An arm with no such conjunct, or one that was itself
    unsupported, is left out and said so in `unsupported` -- the later arm's
    witness may then still be shadowed.
    """
    own_fields = {c.field.spec.qualified_name for c in own or []}
    negations: list[FieldConstraint] = []
    skipped = any_earlier_unsupported
    for arm_id, conjuncts in arms.items():
        if not arm_id.startswith("WHEN_") or arm_id == "WHEN_OTHER":
            continue
        negated: FieldConstraint | None = None
        if len(conjuncts) == 1:
            negated = _negate_constraint(conjuncts[0])
        else:
            # A conjunct on a field this arm leaves free first; then one on a
            # field it tests, if the negation still admits its own value
            # (`WHEN 0 THRU 17 / WHEN 18 THRU 64`: NOT <= 17, not NOT >= 0).
            ordered = sorted(
                conjuncts,
                key=lambda c: c.field.spec.qualified_name in own_fields,
            )
            for conjunct in ordered:
                candidate = _negate_constraint(conjunct)
                if candidate is None:
                    continue
                if not _admits(candidate, [*(own or []), *negations]):
                    continue
                negated = candidate
                break
        if negated is None:
            skipped = True
            continue
        if not any(_same_constraint(negated, other) for other in negations):
            negations.append(negated)
    if skipped:
        note = (
            f"{origin}: not every earlier WHEN arm could be negated, so this "
            "arm's witness may satisfy an earlier arm and never reach it"
        )
        if note not in unsupported:
            unsupported.append(note)
    return negations


def _record_disjunct_lengths(
    lengths: dict[str, int],
    base_arm_id: str,
    variants: list[list[FieldConstraint]],
) -> None:
    """Note each OR-split variant's own conjunct count, under the arm id
    :func:`_register_variants` gives it."""
    if len(variants) < 2:
        return
    for position, variant in enumerate(variants, start=1):
        lengths[f"{base_arm_id}#{position}"] = sum(
            1 for c in variant if not isinstance(c, CorrelationConstraint)
        )


def _isolate_disjuncts(
    variants: list[list[FieldConstraint]],
    origin: str,
    unsupported: list[str],
) -> list[list[FieldConstraint]]:
    """Each OR disjunct's variant, with every other disjunct negated (#834).

    A scenario named for one disjunct (``WHEN TYPE-B OR WS-AMT > 1000
    [WS-AMT > 1000]``) must reach the arm through that disjunct: left free,
    the others could hold too (WS-TYPE 'B'), and the boundary case derived
    from it (1000.01) would test nothing about the comparison. A disjunct is
    negated as an earlier WHEN is (one conjunct, on a field this variant
    leaves free first), and only when the negation still admits this
    variant's own values; one that cannot be is left free, and `unsupported`
    says so.
    """
    if len(variants) < 2:
        return variants
    isolated: list[list[FieldConstraint]] = []
    for position, variant in enumerate(variants):
        own = [c for c in variant if not isinstance(c, CorrelationConstraint)]
        own_fields = {c.field.spec.qualified_name for c in own}
        extra: list[FieldConstraint] = []
        complete = True
        for other_position, other in enumerate(variants):
            if other_position == position:
                continue
            conjuncts = [c for c in other if not isinstance(c, CorrelationConstraint)]
            if len(conjuncts) != len(other) or not conjuncts:
                complete = False
                continue
            ordered = sorted(
                conjuncts, key=lambda c: c.field.spec.qualified_name in own_fields
            )
            negated: FieldConstraint | None = None
            for conjunct in ordered:
                candidate = _negate_constraint(conjunct)
                if candidate is not None and _admits(candidate, [*own, *extra]):
                    negated = candidate
                    break
            if negated is None:
                complete = False
            elif not any(_same_constraint(negated, done) for done in [*own, *extra]):
                extra.append(negated)
        if not complete:
            note = (
                f"{origin}: disjunct {position + 1} is not isolated from the "
                "other OR disjuncts; its scenario may reach the arm through "
                "another one"
            )
            if note not in unsupported:
                unsupported.append(note)
        isolated.append(variant + extra)
    return isolated


def _same_constraint(a: FieldConstraint, b: FieldConstraint) -> bool:
    return (
        a.field.spec.qualified_name == b.field.spec.qualified_name
        and a.op == b.op
        and tuple(a.values) == tuple(b.values)
        and a.negated == b.negated
    )


def _admits(candidate: FieldConstraint, own: list[FieldConstraint]) -> bool:
    """Whether `candidate` and the constraints of `own` on its field have a
    common value."""

    name = candidate.field.spec.qualified_name
    same = [c for c in own if c.field.spec.qualified_name == name]
    try:
        return not isinstance(
            solve(candidate.field.spec, [*same, candidate]), Unsatisfiable
        )
    except Exception:
        logger.debug(
            "constraint solve failed for %s", candidate.field.spec, exc_info=True
        )
        return False


def _negate_prior_arms(
    arms: dict[str, list[FieldConstraint]],
    origin: str,
    unsupported: list[str],
) -> list[FieldConstraint] | None:
    """WHEN OTHER's real condition: the negation of every preceding arm.

    Modeled for the shape that actually dominates real COBOL -- an
    ``EVALUATE`` whose every arm is a single equality-or-membership test on
    the *same* field (``EVALUATE TYPE-P-BAL / WHEN "05" / WHEN "09" / WHEN
    OTHER``, or its ``EVALUATE TRUE / WHEN <88>`` spelling). There the
    negation is exactly one ``not_in_set`` over the union of every arm's
    values, which is both sound and solvable.

    Anything else (arms over different fields, conjunctions, relational or
    class tests) needs a real disjunction the FieldConstraint vocabulary
    cannot express: the reason goes into `unsupported` and the result is
    ``None`` -- distinct from ``[]`` ("no earlier arm, so nothing to
    negate"), so the caller can record the arm in
    `BranchConstraints.unmodeled_arms` rather than hand a planner an empty
    list it would solve as "anything goes" (#509).

    Leaving it unconstrained unconditionally, as v1 did, was not the neutral
    choice it looks like: an unconstrained level-88 field is generated by
    drawing from ``spec.condition_values`` (see generators/data/values.py), so
    every row of the scenario named for the OTHER arm got one of the very
    values that arm excludes. The scenario could not reach its own branch --
    deterministically, not just often.
    """
    prior = [cs for arm_id, cs in arms.items() if arm_id != "WHEN_OTHER"]
    if not prior:
        return []

    field: ResolvedField | None = None
    values: list[str] = []
    for conjuncts in prior:
        if len(conjuncts) != 1:
            unsupported.append(
                f"{origin}: not modeled -- a prior arm is a conjunction of "
                "more than one constraint"
            )
            return None
        constraint = conjuncts[0]
        if not constraint.exhaustive:
            unsupported.append(
                f"{origin}: not modeled -- a prior arm tests a condition name "
                f"whose values on {constraint.field.spec.qualified_name} cannot "
                "be listed exhaustively (a THRU range or figurative constant), "
                "so its negation is not a not_in_set"
            )
            return None
        if constraint.op not in ("eq", "in_set") or constraint.negated:
            unsupported.append(
                f"{origin}: not modeled -- a prior arm uses {constraint.op}, "
                "which does not negate to a single not_in_set"
            )
            return None
        if field is None:
            field = constraint.field
        elif field.spec.qualified_name != constraint.field.spec.qualified_name:
            unsupported.append(
                f"{origin}: not modeled -- prior arms test different fields "
                f"({field.spec.qualified_name}, "
                f"{constraint.field.spec.qualified_name})"
            )
            return None
        values.extend(constraint.values)

    if field is None or not values:
        return []
    # Preserve first-seen order while removing duplicates, so the constraint
    # is stable for the same program (witness picking is deterministic).
    deduped = tuple(dict.fromkeys(values))
    return [FieldConstraint(field, "not_in_set", deduped, origin, False)]


def _extract_condition_name_value(
    name: str,
    negate: bool,
    index: ProgramLayoutIndex,
    fed_names: set[str],
    origin: str,
    unsupported: list[str],
) -> FieldConstraint | None:
    if not name.strip():
        unsupported.append(f"{origin}: condition-name test missing operand")
        return None
    resolved = index.resolve(name.strip())
    if resolved is None:
        unsupported.append(f"{origin}: unresolvable operand: {name}")
        return None
    if not resolved.spec.condition_values:
        unsupported.append(
            f"{origin}: bare condition name resolves to a non-condition field: "
            f"{resolved.spec.qualified_name}"
        )
        return None
    if not _is_boundary_fed(resolved, fed_names):
        unsupported.append(
            f"{origin}: field not boundary-fed: {resolved.spec.qualified_name}"
        )
        return None
    # THIS condition name's own VALUEs, not the union of every 88 under the
    # parent field. `resolve()` deliberately maps an 88 to its parent, and
    # `FieldSpec.condition_values` is deliberately that union ("any value that
    # could apply to this field" -- what the value factory wants), so reading
    # the union here made `WHEN TYPE-P-BAL-M` and `WHEN TYPE-P-BAL-F` produce
    # byte-identical `in_set ("05", "09")` constraints: the solver picked the
    # first for both, and the scenario named for the second arm was seeded
    # with the first arm's value and never reached the branch it was named
    # for. Falls back to the union only when the name did not resolve through
    # the condition index at all (a plain field that happens to own 88s),
    # preserving the previous behavior for that path.
    own_values = index.condition_values(name.strip())
    raw_values = index.condition_raw_values(name.strip())
    if own_values is None or raw_values is None:
        values = tuple(resolved.spec.condition_values)
        op = "not_in_set" if negate else "in_set"
        return FieldConstraint(resolved, op, values, origin, False)

    upper_raw = [value.strip().upper() for value in raw_values]
    if "ALL" in upper_raw:
        # A bare ``ALL`` with nothing repeatable after it.
        unsupported.append(
            f"{origin}: condition name {name.strip()} has a VALUE ALL literal, "
            "which is not modeled in v1"
        )
        return None
    # ``VALUE ALL 'X'`` is the one value that fills the field with X (which
    # is what ``own_values`` already holds, expanded to the field's width);
    # ``VALUE ALL SPACES`` is the figurative constant SPACES.
    upper_raw = [
        (all_literal_operand(value) or value).strip().upper() for value in raw_values
    ]
    figuratives = [value for value in upper_raw if value in _FIGURATIVE_NAMES]
    if figuratives and len(upper_raw) == 1:
        # `88 BLANK-NAME VALUE SPACES` is the figurative comparison `IF
        # NAME = SPACES`, and gets exactly that constraint. Read as an
        # in_set, the word itself became the witness ("SPACES", rendered
        # "SPA" into a PIC X(3)), which satisfies neither arm.
        return FieldConstraint(
            resolved, "figurative", (figuratives[0],), origin, negated=negate
        )
    kinds = index.condition_raw_kinds(name.strip())
    exhaustive = condition_values_exhaustive(
        list(raw_values), resolved.spec.decimal_digits, list(kinds or ())
    )
    if negate and not exhaustive:
        # `NOT <88>` as a not_in_set over the listed values is only sound
        # when the list is the whole condition. For `VALUE 1 THRU 999999` it
        # is the first 65 values, and the solver's midpoint (499999) sat
        # squarely inside the range the arm excludes.
        unsupported.append(
            f"{origin}: NOT {name.strip()} is not modeled -- its values on "
            f"{resolved.spec.qualified_name} (a THRU range or figurative "
            "constant) cannot be listed exhaustively"
        )
        return None
    values = tuple(v for v in own_values if v.upper() not in _FIGURATIVE_NAMES)
    if not values:
        unsupported.append(
            f"{origin}: condition name {name.strip()} has no literal VALUE to model"
        )
        return None
    op = "not_in_set" if negate else "in_set"
    return FieldConstraint(resolved, op, values, origin, False, exhaustive=exhaustive)


def _build_register_relational(
    left_text: str,
    op: str,
    right_text: str,
    origin: str,
    unsupported: list[str],
    *,
    quoted_operands: bool,
    site: _CarrierSite,
) -> tuple[bool, FieldConstraint | None]:
    # RETURN-CODE (or a field MOVEd from it) right after a CALL: the
    # callee sets it, so the CALL's mock supplies it (#831).
    for text, other, flip in (
        (left_text, right_text, False),
        (right_text, left_text, True),
    ):
        returned = site.carriers.call_return_code(site, text)
        register = "RETURN-CODE"
        if returned is None:
            # SQLCODE (or a field MOVEd from it) right after an EXEC SQL:
            # the statement's mock reports it (#840).
            returned = site.carriers.sql_code(site, text)
            register = "SQLCODE"
        if returned is None:
            continue
        if isinstance(returned, str):
            unsupported.append(f"{origin}: {returned}")
            return True, None
        if not other or not _is_literal_operand(other, quoted=quoted_operands):
            unsupported.append(
                f"{origin}: {register} compared with a non-literal operand: {other!r}"
            )
            return True, None
        return True, FieldConstraint(
            returned,
            _FLIPPED_RELATIONAL[op] if flip else op,
            (_literal_value(other),),
            origin,
            negated=False,
        )
    return False, None


def _fold_constant_pair(
    left_text: str,
    left_field: ResolvedField,
    right_text: str,
    right_field: ResolvedField,
    index: ProgramLayoutIndex,
) -> tuple[str, ResolvedField | None, str, ResolvedField | None]:
    # A WORKING-STORAGE item the program never changes is its VALUE.
    right_constant = _constant_of(right_field, index)
    left_constant = _constant_of(left_field, index)
    if right_constant is not None and left_constant is None:
        return left_text, left_field, right_constant, None
    if left_constant is not None and right_constant is None:
        return left_constant, None, right_text, right_field
    return left_text, left_field, right_text, right_field


def _resolve_relational_operands(
    left_text: str,
    op: str,
    right_text: str,
    index: ProgramLayoutIndex,
    origin: str,
    unsupported: list[str],
    site: _CarrierSite | None,
) -> tuple[ResolvedField, str, str] | FieldConstraint | None:
    left_field = index.resolve(left_text)
    right_field = index.resolve(right_text) if right_text else None
    if left_field is not None and right_field is not None:
        left_text, left_field, right_text, right_field = _fold_constant_pair(
            left_text, left_field, right_text, right_field, index
        )
    if left_field is not None and right_field is not None:
        if site is not None:
            correlation = site.correlation(left_field, op, right_field, origin)
            if correlation is not None:
                return correlation
        unsupported.append(
            f"{origin}: comparison between two resolved fields not supported in v1: "
            f"{left_field.spec.qualified_name} vs {right_field.spec.qualified_name}"
        )
        return None
    if left_field is not None:
        return left_field, op, right_text
    if right_field is not None:
        return right_field, _FLIPPED_RELATIONAL[op], left_text
    if "RETURN-CODE" in (
        left_text.strip().upper(),
        (right_text or "").strip().upper(),
    ):
        unsupported.append(
            f"{origin}: RETURN-CODE is modeled only in an IF or EVALUATE "
            "after a CALL in the same paragraph"
        )
        return None
    unsupported.append(
        f"{origin}: unresolvable operand(s) in comparison: {left_text!r} / {right_text!r}"
    )
    return None


def _build_field_value_constraint(
    field_ref: ResolvedField,
    op: str,
    value_text: str,
    fed_names: set[str],
    origin: str,
    unsupported: list[str],
    *,
    quoted_operands: bool,
) -> FieldConstraint | None:
    if not _is_boundary_fed(field_ref, fed_names):
        unsupported.append(
            f"{origin}: field not boundary-fed: {field_ref.spec.qualified_name}"
        )
        return None
    if not value_text:
        unsupported.append(
            f"{origin}: comparison missing operand for field {field_ref.spec.qualified_name}"
        )
        return None

    figurative = _figurative_name(value_text)
    if figurative is not None:
        if op not in ("eq", "ne"):
            unsupported.append(
                f"{origin}: unsupported relational comparison against figurative constant"
            )
            return None
        return FieldConstraint(
            field_ref, "figurative", (figurative,), origin, negated=(op == "ne")
        )

    if not _is_literal_operand(value_text, quoted=quoted_operands):
        # A data item, a subscripted table element, an expression -- something
        # whose value only the running program knows. Treating the operand's
        # source text as the compared-against value fabricates a constraint
        # nothing can satisfy, and (worse) leaves the arm counted as targeted
        # with no gap recorded. Report it the same way a comparison between
        # two *resolvable* fields is reported above: this is the same case,
        # differing only in whether the layout index happened to resolve it.
        unsupported.append(
            f"{origin}: comparison against a non-literal operand not supported "
            f"in v1: {field_ref.spec.qualified_name} {op} {value_text!r}"
        )
        return None

    return _literal_constraint(
        field_ref,
        op,
        _literal_value(value_text),
        origin,
        unsupported,
        # The SEARCH WHEN / EVALUATE TRUE text keeps a string literal's
        # quotes too, so a quoted operand is a character comparison on
        # every path, not only the IF's.
        quoted=_is_quoted_text(value_text),
    )


def _build_relational_constraint(
    left_text: str,
    op: str,
    right_text: str,
    index: ProgramLayoutIndex,
    fed_names: set[str],
    origin: str,
    unsupported: list[str],
    *,
    quoted_operands: bool = True,
    site: _CarrierSite | None = None,
) -> FieldConstraint | None:
    if not left_text:
        unsupported.append(f"{origin}: comparison missing left operand")
        return None
    left_text = _fold_cics_value(left_text)
    right_text = _fold_cics_value(right_text) if right_text else right_text
    if site is not None:
        handled, reg_constraint = _build_register_relational(
            left_text,
            op,
            right_text,
            origin,
            unsupported,
            quoted_operands=quoted_operands,
            site=site,
        )
        if handled:
            return reg_constraint
    resolved = _resolve_relational_operands(
        left_text, op, right_text, index, origin, unsupported, site
    )
    if resolved is None or isinstance(resolved, FieldConstraint):
        return resolved
    field_ref, resolved_op, value_text = resolved
    return _build_field_value_constraint(
        field_ref,
        resolved_op,
        value_text,
        fed_names,
        origin,
        unsupported,
        quoted_operands=quoted_operands,
    )


# -- EVALUATE selector dispatch -----------------------------------------------


def _evaluate_compound_variants(
    member: Any,
    index: ProgramLayoutIndex,
    fed_names: set[str],
    origin: str,
    unsupported: list[str],
    site: _CarrierSite | None = None,
) -> list[list[FieldConstraint]] | None:
    """An EVALUATE TRUE ``WHEN`` holding a compound condition (``WHEN
    TYPE-RETAIL AND IN-AGE < 18``), as AND-conjunct variants built through
    the tree IF uses (one per OR leg); ``[]`` when it could not be
    extracted (the reason is in `unsupported`), None for any other
    selector, which the ordinary selector path handles."""
    selectors = getattr(member, "selectors", None) or []
    trees = getattr(member, "condition_trees", None) or []
    if len(selectors) != 1 or not isinstance(selectors[0], dict) or not trees:
        return None
    sel = selectors[0]
    if sel.get("type") != "Condition" or "operator" not in sel:
        return None
    tree = trees[0]
    if tree is None:
        return None
    local: list[str] = []
    variants = _extract_expr(tree, False, index, fed_names, origin, local, site)
    unsupported.extend(local)
    if local:
        # A conjunction is only as modeled as every one of its conjuncts,
        # and a disjunction missing a leg cannot be negated for the arms
        # after it: both stay unsupported, as before.
        return []
    return variants


def _extract_evaluate_true_selector(
    sel: dict[str, Any],
    sel_type: Any,
    index: ProgramLayoutIndex,
    fed_names: set[str],
    origin: str,
    unsupported: list[str],
    site: _CarrierSite | None,
) -> list[FieldConstraint] | None:
    # The EVALUATE parser never emits an "Identifier" selector type (see
    # evaluate_parser.py's _build_selector): a bare condition-name like
    # `WHEN F1-VALID` arrives as {"type": "Literal", "value": ...}, same
    # as a data-driven literal selector -- only `is_true_form` tells
    # them apart.
    if sel_type == "Literal":
        constraint = _extract_condition_name_value(
            str(sel.get("value", "")), False, index, fed_names, origin, unsupported
        )
        return [constraint] if constraint is not None else None
    if sel_type == "Condition" and "operator" not in sel:
        # A single relational comparison with no AND/OR joins -- reuse
        # the same minimal text parser SEARCH WHEN conditions need,
        # since this selector is raw text here too.
        constraint = _parse_relational_text(
            str(sel.get("text", "")),
            index,
            fed_names,
            origin,
            unsupported,
            site,
        )
        return [constraint] if constraint is not None else None
    unsupported.append(
        f"{origin}: EVALUATE TRUE selector type {sel_type!r} not supported in v1"
    )
    return None


def _resolve_evaluate_subject(
    subject: str | CobolExpression,
    index: ProgramLayoutIndex,
    fed_names: set[str],
    origin: str,
    unsupported: list[str],
    site: _CarrierSite | None,
) -> ResolvedField | None:
    if not isinstance(subject, str):
        unsupported.append(
            f"{origin}: EVALUATE subject is a computed expression, not a bare field reference"
        )
        return None
    returned = (
        site.carriers.call_return_code(site, subject) if site is not None else None
    )
    if returned is None and site is not None:
        returned = site.carriers.sql_code(site, subject)
    if isinstance(returned, str):
        unsupported.append(f"{origin}: {returned}")
        return None
    resolved = returned if returned is not None else index.resolve(subject.strip())
    if resolved is None:
        unsupported.append(f"{origin}: unresolvable EVALUATE subject: {subject}")
        return None
    if returned is None and not _is_boundary_fed(resolved, fed_names):
        unsupported.append(
            f"{origin}: field not boundary-fed: {resolved.spec.qualified_name}"
        )
        return None
    return resolved


def _extract_evaluate_literal_selector(
    resolved: ResolvedField,
    sel: dict[str, Any],
    index: ProgramLayoutIndex,
    origin: str,
    unsupported: list[str],
) -> list[FieldConstraint] | None:
    # The lexer strips quotes before a selector dict is built, so `WHEN "AB"`
    # and `WHEN WS-OTHER` arrive here indistinguishable by value alone. The
    # only discriminator left is whether the value names a real data item:
    # if it resolves, it is an identifier and the comparison is against a
    # value only the running program knows -- the same fabrication
    # `_build_relational_constraint` refuses. A string literal that happens
    # to equal a data name is reported unsupported rather than modelled;
    # that is the rare case, and it errs toward the visible answer.
    value = str(sel.get("value", ""))
    quoted = bool(sel.get("quoted"))
    if not quoted:
        # ``WHEN DFHRESP(NOTFND)``: the number the CICS translator puts
        # there, as the IF path folds it.
        folded = _fold_cics_value(value)
        if folded != value:
            return [FieldConstraint(resolved, "eq", (folded,), origin, False)]
    if sel.get("expression") or (
        not quoted and not _is_literal_operand(value, quoted=False)
    ):
        # ``WHEN WS-N + 1`` / ``WHEN WS-B (1:2)``: a value the running
        # program computes, not the literal text (#333).
        unsupported.append(
            f"{origin}: WHEN selector is a computed operand rather than a "
            f"literal, which is not supported in v1: {value}"
        )
        return None
    if sel.get("figurative"):
        # ``WHEN SPACES`` is the figurative constant, not the six
        # characters S-P-A-C-E-S: model it as the IF path does.
        figurative = _figurative_name(value)
        if figurative is None:
            unsupported.append(
                f"{origin}: WHEN figurative constant not supported in v1: {value}"
            )
            return None
        return [FieldConstraint(resolved, "figurative", (figurative,), origin, False)]
    if not quoted:
        named = index.resolve(value)
        if named is not None:
            constant = _constant_of(named, index)
            if constant is not None:
                # ``WHEN DFHENTER``: a WORKING-STORAGE item the program never
                # changes is its VALUE, as on the IF path (#803).
                return [
                    FieldConstraint(
                        resolved, "eq", (_literal_value(constant),), origin, False
                    )
                ]
            unsupported.append(
                f"{origin}: WHEN selector names a data item rather than a "
                f"literal, which is not supported in v1: {value}"
            )
            return None
    constraint = _literal_constraint(
        resolved,
        "eq",
        _literal_value(value),
        origin,
        unsupported,
        quoted=quoted,
    )
    return [constraint] if constraint is not None else None


def _extract_evaluate_selector(
    selectors: list[Any],
    subject: str | CobolExpression,
    is_true_form: bool,
    index: ProgramLayoutIndex,
    fed_names: set[str],
    origin: str,
    unsupported: list[str],
    site: _CarrierSite | None = None,
) -> list[FieldConstraint] | None:
    if not selectors:
        unsupported.append(f"{origin}: WHEN clause has no selectors")
        return None
    sel = selectors[0]
    if not isinstance(sel, dict):
        unsupported.append(f"{origin}: malformed selector")
        return None
    sel_type = sel.get("type")

    if sel_type == "Any":
        return []

    if is_true_form:
        return _extract_evaluate_true_selector(
            sel, sel_type, index, fed_names, origin, unsupported, site
        )

    if sel_type == "Condition":
        unsupported.append(
            f"{origin}: compound WHEN condition text not structurally parseable in v1"
        )
        return None

    resolved = _resolve_evaluate_subject(
        subject, index, fed_names, origin, unsupported, site
    )
    if resolved is None:
        return None

    if sel_type == "Literal":
        return _extract_evaluate_literal_selector(
            resolved, sel, index, origin, unsupported
        )
    if sel_type == "Range":
        return _range_constraints(resolved, sel, index, origin, unsupported)

    unsupported.append(f"{origin}: unrecognized selector type: {sel_type!r}")
    return None


def _range_constraints(
    resolved: ResolvedField,
    sel: Any,
    index: ProgramLayoutIndex,
    origin: str,
    unsupported: list[str],
) -> list[FieldConstraint] | None:
    """``WHEN start THRU end`` on *resolved*: ``ge start`` and ``le end``."""
    computed = [
        str(sel.get(key, ""))
        for key in ("start", "end")
        if not sel.get(f"{key}_quoted")
        and not _is_literal_operand(str(sel.get(key, "")), quoted=False)
    ]
    if computed:
        unsupported.append(
            f"{origin}: WHEN range bound is a computed operand rather than "
            f"a literal, which is not supported in v1: {', '.join(computed)}"
        )
        return None
    start = _literal_value(str(sel.get("start", "")))
    end = _literal_value(str(sel.get("end", "")))
    named_bounds = [
        bound
        for bound, key in ((start, "start"), (end, "end"))
        if not sel.get(f"{key}_quoted") and index.resolve(bound) is not None
    ]
    if named_bounds:
        unsupported.append(
            f"{origin}: WHEN range bound names a data item rather than a "
            f"literal, which is not supported in v1: {', '.join(named_bounds)}"
        )
        return None
    bounds = [
        _literal_constraint(
            resolved,
            op,
            bound,
            origin,
            unsupported,
            quoted=bool(sel.get(f"{key}_quoted")),
        )
        for op, bound, key in (("ge", start, "start"), ("le", end, "end"))
    ]
    if None in bounds:
        return None
    return [bound for bound in bounds if bound is not None]


# -- SEARCH WHEN / EVALUATE TRUE relational text ------------------------------


def _parse_relational_text(
    text: str,
    index: ProgramLayoutIndex,
    fed_names: set[str],
    origin: str,
    unsupported: list[str],
    site: _CarrierSite | None = None,
) -> FieldConstraint | None:
    text = (text or "").strip()
    if not text:
        unsupported.append(f"{origin}: SEARCH WHEN has no condition text")
        return None
    text = _symbolize_relational_words(text)

    if _LOGICAL_CONNECTIVE_RE.search(_mask_quoted(text)):
        # A compound condition: the regex below would take everything after
        # the first operator, AND/OR included, as the right-hand literal --
        # a made-up value no record can carry to reach the arm.
        unsupported.append(
            f"{origin}: compound condition text (AND/OR) not structurally "
            f"parseable in v1: {text!r}"
        )
        return None

    match = _RELATIONAL_TEXT_RE.match(text)
    if match:
        left, op_token, right = match.groups()
        canon = _RELATIONAL_TEXT_OP_CANON.get(
            re.sub(r"\s+", "", op_token.strip().upper())
        )
        if canon and left.strip():
            return _build_relational_constraint(
                left.strip(),
                canon,
                right.strip(),
                index,
                fed_names,
                origin,
                unsupported,
                # SEARCH WHEN / EVALUATE TRUE text: a bare word stays
                # admissible here -- see _is_literal_operand.
                quoted_operands=False,
                site=site,
            )

    class_match = _CLASS_TEXT_RE.match(text)
    if class_match:
        # ``WHEN LK-ID NOT NUMERIC`` / ``WHEN WS-AMT IS POSITIVE``: the class
        # and sign tests the IF path models from the condition tree.
        name, is_not, class_word = class_match.groups()
        return _class_or_sign_constraint(
            name,
            re.sub(r"\s+", "", class_word.upper()),
            bool(is_not),
            index,
            fed_names,
            origin,
            unsupported,
        )

    if _BARE_IDENTIFIER_RE.match(text):
        return _extract_condition_name_value(
            text, False, index, fed_names, origin, unsupported
        )

    unsupported.append(
        f"{origin}: SEARCH WHEN condition text not structurally parseable in v1: {text!r}"
    )
    return None


# -- boundary-fed / figurative / literal helpers ------------------------------


# -- cross-record carriers ------------------------------------------------------

#: Xref roles that may change an item's value.
_WRITING_ROLES = frozenset(
    {"write", "call-argument", "host-variable", "reference", "file-operation"}
)


#: :meth:`_Carriers.cics_response` walk results besides a command's line.
_RESP_UNSET = 0
_RESP_UNKNOWN = -1


def _cics_response_lines(
    boundary_report: BoundaryReport, index: ProgramLayoutIndex
) -> dict[str, frozenset[int]]:
    """Upper-cased qualified name -> the lines of the EXEC CICS commands
    whose RESP / RESP2 option names that field (#525)."""
    lines: dict[str, set[int]] = {}
    for boundary in boundary_report.boundaries:
        if boundary.ref.category != "CICS" or not boundary.ref.line:
            continue
        for name in boundary.response_fields:
            resolved = index.resolve(name)
            if resolved is not None:
                lines.setdefault(resolved.spec.qualified_name.upper(), set()).add(
                    boundary.ref.line
                )
    return {name: frozenset(found) for name, found in lines.items()}


def _tag_cics_responses(
    branches: list[BranchConstraints], carriers: _Carriers, index: ProgramLayoutIndex
) -> None:
    """Mark every conjunct on a CICS response field with the commands that
    set the field and the one whose answer the decision reads (#525).

    On a field several commands share, a conjunct tied to one command moves
    to that command's own field (:meth:`ProgramLayoutIndex.cics_response`,
    #527), so a check nested in an earlier command's success arm is solved
    apart from it rather than against the same value."""
    if not carriers.cics_responses:
        return
    for branch in branches:
        site = _CarrierSite(
            carriers, branch.parent_proc or "", branch.line or 0, branch.enclosing
        )
        for arm_id, constraints in branch.arms.items():
            tagged: list[FieldConstraint] = []
            for constraint in constraints:
                qualified = constraint.field.spec.qualified_name
                sites = carriers.cics_responses.get(qualified.upper())
                if sites:
                    answered_by = carriers.cics_response(site, qualified)
                    field_ = constraint.field
                    if answered_by is not None and len(sites) > 1:
                        field_ = index.cics_response(answered_by, field_)
                    constraint = replace(
                        constraint,
                        field=field_,
                        response_sites=tuple(sorted(sites)),
                        answered_by=answered_by,
                    )
                tagged.append(constraint)
            branch.arms[arm_id] = tagged


#: The nested bodies a statement sits in that are not branch arms
#: (`_Carriers._body_chains`).
_BodyChain = tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class _CarrierSite:
    """Where a comparison sits, for deciding whether a field it names
    carries a value from the previous record (`_Carriers.correlation`)."""

    carriers: _Carriers
    paragraph: str
    line: int
    enclosing: tuple[tuple[str, str], ...]

    def correlation(
        self,
        left: ResolvedField,
        op: str,
        right: ResolvedField,
        origin: str,
    ) -> CorrelationConstraint | None:
        return self.carriers.correlation(self, left, op, right, origin)


class _Carriers:
    """Working-storage items that hold a boundary-fed field's value from one
    record to the next: ``MOVE F1-KEY TO WS-PREV-KEY`` at the end of the
    paragraph that compares ``F1-KEY = WS-PREV-KEY``.

    "Exact by construction, or absent": an item is a carrier only when all
    of these hold, and a comparison naming anything else stays unsupported
    as before --

    * it is not boundary-fed itself, is declared once, and neither it nor a
      group above it REDEFINES or is REDEFINED;
    * the only statement that may change it, or any group above it, or set
      one of its level-88 names, is one ``MOVE source TO it`` (xref roles);
    * that MOVE is not CORRESPONDING, its source is a single boundary-fed
      field, and it sits unconditionally (no enclosing branch arm) in the
      comparison's own paragraph, *after* the comparison -- so when the
      comparison runs, the item still holds the value the previous run of the
      paragraph moved there.

    A MOVE before the comparison would carry the *current* record, which is
    not a cross-record correlation; it stays unsupported.
    """

    def __init__(
        self,
        ctx: ProgramContext,
        procedure: CobolDivision,
        index: ProgramLayoutIndex,
        fed_names: set[str],
    ) -> None:
        self._ctx = ctx
        self._ast = ctx.ast
        self._procedure = procedure
        self._index = index
        self._fed = fed_names
        self._moves: dict[str, list[tuple[str, MoveStatement, bool]]] | None = None
        self._by_paragraph: dict[str, list[tuple[Any, Any]]] | None = None
        #: Lines of the executable EXEC SQL boundaries (:meth:`sql_code`).
        self.sql_lines: set[int] = set()
        #: Response field -> the EXEC CICS lines naming it (:meth:`cics_response`).
        self.cics_responses: dict[str, frozenset[int]] = {}
        self._paragraph_order: list[str] | None = None
        self._chains: dict[int, _BodyChain] | None = None
        #: ``id()`` -> statement, for the owners `_body_chains` names.
        self._owners: dict[int, Any] = {}
        #: RESP field -> `_response_carriers`.
        self._carriers_of: dict[str, frozenset[str]] = {}
        #: Paragraph -> `_unconditional_lines`.
        self._unconditional: dict[str, frozenset[int]] = {}
        #: Line -> how many statements start on it.
        self._line_starts: dict[int, int] | None = None

    def _collect(self) -> dict[str, list[tuple[str, MoveStatement, bool]]]:
        if self._moves is None:
            self._moves = {}
            for paragraph, statement, enclosing in _walk_statements(self._procedure):
                if not isinstance(statement, MoveStatement):
                    continue
                for target in statement.targets:
                    resolved = self._index.resolve(str(target))
                    if resolved is not None:
                        self._moves.setdefault(
                            resolved.spec.qualified_name.upper(), []
                        ).append((paragraph or "", statement, bool(enclosing)))
        return self._moves

    def _paragraph_statements(self, paragraph: str) -> list[tuple[Any, Any]]:
        """Every statement of *paragraph*, nested ones included, in source
        order, each with its enclosing ``(branch_id, arm_id)`` chain."""
        if self._by_paragraph is None:
            self._by_paragraph = {}
            for name, statement, enclosing in _walk_statements(self._procedure):
                self._by_paragraph.setdefault((name or "").upper(), []).append(
                    (statement, tuple(enclosing))
                )
        return self._by_paragraph.get(paragraph.upper(), [])

    def _preceding_statements(self, site: _CarrierSite) -> list[tuple[Any, Any]]:
        return [
            (s, enclosing)
            for s, enclosing in self._paragraph_statements(site.paragraph)
            if s.location is not None and s.location.line < site.line
        ]

    @staticmethod
    def _always_runs(enclosing: Any, here: tuple[tuple[str, str], ...]) -> bool:
        # On every path to the comparison: its branch arms are the
        # comparison's own, or enclose them.
        return tuple(enclosing) == here[: len(enclosing)]

    def _written_qualified_names(self, statement: Any) -> set[str | None]:
        return {
            (r.spec.qualified_name.upper() if r is not None else None)
            for r in (self._index.resolve(str(t)) for t in _write_targets(statement))
        }

    def _register_move_line(
        self,
        name: str,
        statements: list[tuple[Any, Any]],
        here: tuple[tuple[str, str], ...],
        is_register: Callable[[Any], bool],
    ) -> int | None:
        resolved = self._index.resolve(name)
        if resolved is None or _is_boundary_fed(resolved, self._fed):
            return None
        qualified = resolved.spec.qualified_name.upper()
        for statement, enclosing in reversed(statements):
            if qualified not in self._written_qualified_names(statement):
                continue
            if (
                isinstance(statement, MoveStatement)
                and is_register(statement.source)
                and self._always_runs(enclosing, here)
            ):
                return int(statement.location.line)
            return None
        return None

    def call_return_code(self, site: _CarrierSite, text: str | None) -> Any:
        """The RETURN-CODE a CALL leaves for the comparison at *site* (#831).

        *text* is ``RETURN-CODE`` itself, or a working field whose last write
        before the comparison is ``MOVE RETURN-CODE TO it``. Its value is
        the RETURN-CODE of the nearest CALL before that, in the same
        paragraph, with nothing else writing RETURN-CODE (or the field) in
        between -- exact by construction, the callee's mock sets it.

        Returns the CALL's synthetic RETURN-CODE field
        (:meth:`ProgramLayoutIndex.call_return_code`), a reason string when
        RETURN-CODE is read but no such CALL is found, or None when *text*
        has nothing to do with RETURN-CODE.
        """
        if not text:
            return None
        name = text.strip().upper()
        statements = self._preceding_statements(site)
        here = tuple(site.enclosing)
        read_at: int | None = site.line
        if name != "RETURN-CODE":
            read_at = self._register_move_line(
                name,
                statements,
                here,
                lambda v: str(v or "").strip().upper() == "RETURN-CODE",
            )
            if read_at is None:
                return None
        for statement, enclosing in reversed(statements):
            if statement.location.line >= read_at:
                continue
            if isinstance(statement, CallStatement):
                if not self._always_runs(enclosing, here):
                    # A CALL in another branch arm may not have run (#831).
                    break
                return self._index.call_return_code(statement.location.line)
            if any(
                str(t).strip().upper() == "RETURN-CODE"
                for t in _write_targets(statement)
            ):
                break
        return (
            "RETURN-CODE is read with no CALL before it in the same paragraph, "
            "so which call sets it is not modeled"
        )

    def sql_code(self, site: _CarrierSite, text: str | None) -> Any:
        """The SQLCODE an EXEC SQL leaves for the comparison at *site* (#840).

        *text* is ``SQLCODE`` itself, or a working field whose last write
        before the comparison is ``MOVE SQLCODE TO it``. Its value is the
        SQLCODE of the nearest executable SQL statement (a boundary) before
        that, in the same paragraph and on every path to the comparison,
        with nothing else writing SQLCODE (or the field) in between -- the
        statement's mock reports it.

        Returns the statement's synthetic SQLCODE field
        (:meth:`ProgramLayoutIndex.sql_code`), a reason string when SQLCODE
        is read but no such statement is found, or None when *text* has
        nothing to do with SQLCODE.
        """
        if not text or not self.sql_lines:
            return None
        name = text.strip().upper()
        statements = self._preceding_statements(site)
        here = tuple(site.enclosing)

        def is_sqlcode(value: Any) -> bool:
            return _leaf_name(str(value or "")) == "SQLCODE"

        read_at: int | None = site.line
        if _leaf_name(name) != "SQLCODE":
            read_at = self._register_move_line(name, statements, here, is_sqlcode)
            if read_at is None:
                return None
        for statement, enclosing in reversed(statements):
            line = statement.location.line
            if line >= read_at:
                continue
            if line in self.sql_lines and _is_exec_sql(statement):
                if not self._always_runs(enclosing, here):
                    break
                verb = str(getattr(statement, "sql_type", "") or "").upper()
                return self._index.sql_code(line, fetch=verb.startswith("FETCH"))
            if isinstance(statement, CallStatement) or any(
                is_sqlcode(t) for t in _write_targets(statement)
            ):
                # A CALL may run SQL of its own; a MOVE to SQLCODE overrides.
                break
        return (
            "SQLCODE is read with no SQL statement before it in the same "
            "paragraph (or another statement may change it first), so which "
            "statement sets it is not modeled"
        )

    def cics_response(self, site: _CarrierSite, qualified: str) -> int | None:
        """The line of the EXEC CICS whose RESP / RESP2 answer the comparison
        at *site* reads in the field *qualified* (#525).

        Most CICS programs keep one response field for every command, so a
        witness on it must reach only the command the comparison reads: the
        last one naming the field before it, in the same paragraph and on
        every path to it, or at the end of a paragraph (or THRU range)
        PERFORMed there. None when another statement may set the field in
        between, the command sits in a branch arm the comparison is not in,
        or no command comes before the comparison in its paragraph (the
        answer then depends on who PERFORMs the paragraph). A command in
        the same inline PERFORM body as the comparison, before it, answers
        it: the body runs the command first on every pass (#529). None, too,
        when the comparison sits in a loop that tests before each pass and
        whose condition reads the field (`_loop_reads`): pinning one
        command's answer may then keep the loop from running at all.
        """
        lines = self.cics_responses.get(qualified.upper())
        if not lines:
            return None
        here = tuple(site.enclosing)
        paragraph = self._paragraph_statements(site.paragraph)
        chains = self._body_chains()
        inside = next(
            (
                chains.get(id(s), ())
                for s, _ in paragraph
                if s.location is not None
                and s.location.line == site.line
                and isinstance(
                    s,
                    (IfStatement, EvaluateStatement, SearchStatement, PerformStatement),
                )
            ),
            (),
        )
        statements = [
            (s, enclosing)
            for s, enclosing in paragraph
            if s.location is not None and s.location.line < site.line
        ]
        found = self._last_response(
            statements,
            qualified.upper(),
            lines,
            lambda enclosing: tuple(enclosing) == here[: len(enclosing)],
            frozenset({site.paragraph.upper()}),
            performed_body=False,
            inside=inside,
        )
        if found <= 0 or self._loop_reads(inside, qualified.upper(), site.paragraph):
            return None
        return found

    def _last_response(
        self,
        statements: list[tuple[Any, Any]],
        qualified: str,
        lines: frozenset[int],
        on_path: Any,
        seen: frozenset[str],
        *,
        performed_body: bool,
        inside: _BodyChain = (),
    ) -> int:
        """:meth:`cics_response` over *statements*, walked backwards: the
        answering command's line, `_RESP_UNSET` when none of them sets the
        field, `_RESP_UNKNOWN` when which one does cannot be told.

        A statement runs on every pass only when *on_path* holds for its
        branch arms, every other nested body it sits in also holds the
        decision (*inside*, `_body_chains`: an inline PERFORM, an AT END or
        INVALID KEY handler may run zero times), and no statement
        before it may skip the rest of the list (`_may_skip_rest`). In the
        decision's own paragraph only NEXT SENTENCE counts: any other
        transfer leaves the paragraph and skips the decision too. In a
        *performed_body* every transfer counts, since a ``GO TO x-EXIT`` or
        ``EXIT PARAGRAPH`` returns to the PERFORM with the rest unrun."""
        chains = self._body_chains()
        first_skip = next(
            (
                position
                for position, (statement, _) in enumerate(statements)
                if _may_skip_rest(statement, performed_body=performed_body)
            ),
            len(statements),
        )
        for position in range(len(statements) - 1, -1, -1):
            statement, enclosing = statements[position]
            chain = chains.get(id(statement), ())
            always = (
                on_path(enclosing)
                and chain == inside[: len(chain)]
                and position <= first_skip
            )
            if isinstance(statement, PerformStatement) and statement.target_paragraph:
                performed = self._performed(statement)
                if performed is None or seen.intersection(performed):
                    return _RESP_UNKNOWN
                body = [
                    entry
                    for name in performed
                    for entry in self._paragraph_statements(name)
                ]
                if statement.perform_type == "SIMPLE" and always:
                    found = self._last_response(
                        body,
                        qualified,
                        lines,
                        lambda nested: not nested,
                        seen.union(performed),
                        performed_body=True,
                    )
                    if found != _RESP_UNSET:
                        return found
                elif self._sets_response(body, qualified, lines, seen.union(performed)):
                    return _RESP_UNKNOWN
                continue
            effect = self._response_effect(statement, qualified, lines)
            if effect == _RESP_UNSET:
                continue
            if effect == _RESP_UNKNOWN or not always:
                return _RESP_UNKNOWN
            return effect
        return _RESP_UNSET

    def _body_chains(self) -> dict[int, _BodyChain]:
        """``id()`` of every statement nested in a body that is not a modeled
        branch arm (an inline PERFORM, AT END, INVALID KEY, NOT ... handler)
        -> those bodies, outermost first, each as ``(id(owner), position)``.
        Its enclosing arm chain does not show that such a statement may not
        run, so it answers only a decision inside the same bodies."""
        if self._chains is None:
            chains: dict[int, _BodyChain] = {}

            def mark(statements: list[Any], chain: _BodyChain) -> None:
                for statement in statements or []:
                    self._owners[id(statement)] = statement
                    if chain:
                        chains[id(statement)] = chain
                    is_branch = isinstance(
                        statement, (IfStatement, EvaluateStatement, SearchStatement)
                    )
                    for position, (arm_id, nested) in enumerate(
                        _nested_statement_lists(statement)
                    ):
                        if arm_id is None or not is_branch:
                            mark(nested, (*chain, (id(statement), position)))
                        else:
                            mark(nested, chain)

            for paragraph in all_paragraphs(self._procedure):
                mark(paragraph.statements, ())
            self._chains = chains
        return self._chains

    def _loop_reads(self, chain: _BodyChain, qualified: str, paragraph: str) -> bool:
        """Whether a body in *chain* is a PERFORM loop that tests before each
        pass (no ``WITH TEST AFTER``) whose UNTIL condition may depend on
        the answer of a command before the loop. A retry loop ``READ;
        PERFORM UNTIL WS-RESP = NORMAL ... READ; IF WS-RESP ...`` runs only
        when the first READ fails, so a scenario failing only the second
        READ never reaches the check. The same holds for a flag the program
        sets from that answer, through a copy (`_may_carry`) or in an arm
        that tests it (`_set_outside`)."""
        for owner_id, _ in chain:
            owner = self._owners.get(owner_id)
            if not isinstance(owner, PerformStatement):
                continue
            if (owner.test_timing or "").upper() == "AFTER":
                continue
            conditions = [owner.until_condition]
            if owner.varying_clause:
                conditions.append(owner.varying_clause.get("until_condition"))
            conditions.extend(c.get("until_condition") for c in owner.after_clauses)
            for condition in conditions:
                if condition is None:
                    continue
                tree = getattr(condition, "condition_tree", None) or condition
                if any(
                    self._may_carry(name, qualified)
                    or self._set_outside(name, owner, paragraph)
                    for name in _condition_field_names(tree)
                ):
                    return True
        return False

    def _set_outside(
        self, operand: str, loop: PerformStatement, paragraph: str
    ) -> bool:
        """Whether the loop-condition *operand* may hold a value that depends
        on what ran before the *loop*: some statement that may change it
        (through it, a group above it or one of its level-88 names, per the
        cross-reference) is neither inside the loop body nor a statement
        that runs whenever the loop is reached (`_unconditional_lines`). A
        write in an IF / EVALUATE arm, a handler, a loop, or another
        paragraph (PERFORMed or reached by GO TO) may follow a command's
        answer; so may anything under a REDEFINES, or a name that resolves
        to no one item. A value copied from the answer is `_may_carry`'s."""
        text = operand.strip()
        if _constant_operand(text):
            return False
        resolved = self._index.resolve(strip_subscripts(text))
        found = None if resolved is None else self._data_chain(resolved)
        if found is None or loop.location is None:
            return True
        segments, chain = found
        if self._redefined(chain) or any(
            isinstance(child, CobolDataItem)
            and not isinstance(child, ConditionNameItem)
            for child in getattr(chain[-1], "children", [])
        ):
            return True
        start = loop.location.line
        end = self._body_end(loop)
        allowed = self._unconditional_lines(paragraph)
        names = [
            " OF ".join(reversed(segments[: depth + 1])) for depth in range(len(chain))
        ]
        names.extend(
            str(child.name)
            for item in chain
            for child in getattr(item, "children", [])
            if isinstance(child, ConditionNameItem)
        )
        report = self._references()
        for name in names:
            entries = report.entries_named(name)
            if len(entries) != 1:
                return True
            for ref in entries[0].references:
                if ref.role not in _WRITING_ROLES:
                    continue
                line = ref.location.line
                if line == start and not _varies_from_constants(loop):
                    return True
                if not (start <= line <= end or (line < start and line in allowed)):
                    return True
        return False

    def _body_end(self, loop: PerformStatement) -> int:
        """The last line a statement of the inline *loop*'s body starts on."""
        end = loop.location.line if loop.location else 0
        for statement_id, chain in self._body_chains().items():
            statement = self._owners.get(statement_id)
            if (
                statement is not None
                and statement.location is not None
                and any(owner == id(loop) for owner, _ in chain)
            ):
                end = max(end, statement.location.line)
        return end

    def _unconditional_lines(self, paragraph: str) -> frozenset[int]:
        """Lines of *paragraph*'s top-level statements that write a fixed
        value (`_fixed_write`), each alone on its line: a paragraph is
        entered at its top, so each runs before any later statement of it
        runs, and leaves the same value whatever any command answered.
        Empty when a NEXT SENTENCE in the paragraph may skip one."""
        key = paragraph.upper()
        cached = self._unconditional.get(key)
        if cached is not None:
            return cached
        statements = self._paragraph_statements(paragraph)
        if self._line_starts is None:
            self._line_starts = {}
            for _, statement, _ in _walk_statements(self._procedure):
                if statement.location is not None:
                    line = statement.location.line
                    self._line_starts[line] = self._line_starts.get(line, 0) + 1
        chains = self._body_chains()
        lines: frozenset[int] = frozenset()
        if not any(isinstance(s, NextSentenceStatement) for s, _ in statements):
            lines = frozenset(
                s.location.line
                for s, enclosing in statements
                if s.location is not None
                and not enclosing
                and id(s) not in chains
                and _fixed_write(s)
                and self._line_starts.get(s.location.line) == 1
            )
        self._unconditional[key] = lines
        return lines

    def _may_carry(self, operand: str, qualified: str) -> bool:
        """Whether the loop-condition *operand* may hold the RESP field
        *qualified*'s value: the field itself, a field written from it
        (`_response_carriers`), or a name that resolves to no one field, so
        whether it does cannot be told."""
        text = operand.strip()
        if _constant_operand(text):
            return False
        resolved = self._index.resolve(strip_subscripts(text))
        if resolved is None:
            return True
        spec = resolved.spec
        if spec.qualified_name.upper() == qualified or spec.redefines:
            return True
        names = {part.upper() for part in (*spec.path, spec.name)}
        names.add(resolved.record.name.upper())
        return bool(names & self._response_carriers(qualified))

    def _response_carriers(self, qualified: str) -> frozenset[str]:
        """Upper-cased names of every item that may receive the RESP field
        *qualified*'s value, the field's own name included: whatever a MOVE,
        COMPUTE, SET, arithmetic statement, READ INTO, STRING / UNSTRING or
        CALL writes when its text names the field or such an item, repeated
        until nothing new is added. Matched by bare name, so a qualified or
        same-named item counts too (it errs toward a carrier)."""
        cached = self._carriers_of.get(qualified)
        if cached is not None:
            return cached
        writes: list[tuple[set[str], set[str]]] = []
        for _, statement, _ in _walk_statements(self._procedure):
            targets = [str(t) for t in _write_targets(statement)]
            if isinstance(statement, CallStatement):
                for parameter in getattr(statement, "using_parameters", None) or ():
                    name = call_argument_data_name(str(getattr(parameter, "name", "")))
                    if name:
                        targets.append(name)
            if not targets:
                continue
            text = strip_translator_arguments(
                " ".join(_strings_in(statement.to_dict()))
            )
            writes.append(
                (
                    {bare_item_name(t) for t in targets},
                    {w.upper() for w in RELAXED_IDENTIFIER_TOKEN_RE.findall(text)},
                )
            )
        # EIBRESP holds the same answer as RESP(...) right after the command.
        carriers = {qualified.rsplit(".", 1)[-1], "EIBRESP"}
        grown = True
        while grown:
            grown = False
            for targets_, words in writes:
                if words & carriers and not targets_ <= carriers:
                    carriers |= targets_
                    grown = True
        found = frozenset(carriers)
        self._carriers_of[qualified] = found
        return found

    def _sets_response(
        self,
        statements: list[tuple[Any, Any]],
        qualified: str,
        lines: frozenset[int],
        seen: frozenset[str],
    ) -> bool:
        """Whether running *statements* may set the field *qualified*."""
        for statement, _ in statements:
            if isinstance(statement, PerformStatement) and statement.target_paragraph:
                performed = self._performed(statement)
                if performed is None:
                    return True
                if seen.intersection(performed):
                    continue
                body = [
                    entry
                    for name in performed
                    for entry in self._paragraph_statements(name)
                ]
                if self._sets_response(body, qualified, lines, seen.union(performed)):
                    return True
            elif self._response_effect(statement, qualified, lines) != _RESP_UNSET:
                return True
        return False

    def _response_effect(
        self, statement: Any, qualified: str, lines: frozenset[int]
    ) -> int:
        """*statement*'s line when it is an EXEC CICS naming the field
        *qualified* in RESP / RESP2, `_RESP_UNKNOWN` when it writes the field
        some other way, else `_RESP_UNSET`."""
        names: list[str]
        if getattr(statement, "node_type", None) == "EXEC_CICS":
            line = statement.location.line if statement.location else 0
            if line in lines:
                return int(line)
            names = list(cics_identifier_options(statement).values())
        else:
            names = [str(t) for t in _write_targets(statement)]
            for parameter in getattr(statement, "using_parameters", None) or ():
                name = call_argument_data_name(str(getattr(parameter, "name", "")))
                if name:
                    names.append(name)
        for name in names:
            resolved = self._index.resolve(name)
            if (
                resolved is not None
                and resolved.spec.qualified_name.upper() == qualified
            ):
                return _RESP_UNKNOWN
        return _RESP_UNSET

    def _performed(self, statement: PerformStatement) -> list[str] | None:
        """The paragraphs ``PERFORM p [THRU q]`` runs, upper-cased, in source
        order; None when a name is not one paragraph's (a SECTION, a name
        declared twice)."""
        if self._paragraph_order is None:
            self._paragraph_order = [
                (paragraph.paragraph_name or "").upper()
                for paragraph in all_paragraphs(self._procedure)
            ]
        order = self._paragraph_order
        first = str(statement.target_paragraph or "").upper()
        last = str(statement.thru_paragraph or first).upper()
        if order.count(first) != 1 or order.count(last) != 1:
            return None
        start, end = order.index(first), order.index(last)
        return order[start : end + 1] if start <= end else None

    def _references(self) -> XrefReport:
        return self._ctx.xref

    def correlation(
        self,
        site: _CarrierSite,
        left: ResolvedField,
        op: str,
        right: ResolvedField,
        origin: str,
    ) -> CorrelationConstraint | None:
        left_fed = _is_boundary_fed(left, self._fed)
        right_fed = _is_boundary_fed(right, self._fed)
        if left_fed == right_fed:
            return None
        fed, carrier = (left, right) if left_fed else (right, left)
        if not left_fed:
            op = _FLIPPED_RELATIONAL[op]
        source = self._carried(site, carrier)
        if source is None:
            return None
        return CorrelationConstraint(
            fed,
            op,
            (),
            origin,
            source=source,
            carrier=carrier.spec.qualified_name,
        )

    def _carried(
        self, site: _CarrierSite, carrier: ResolvedField
    ) -> ResolvedField | None:
        """The boundary-fed field *carrier* holds from the previous record,
        or None when it is not a carrier at this site."""
        qname = carrier.spec.qualified_name.upper()
        moves = self._collect().get(qname, [])
        if len(moves) != 1:
            return None
        paragraph, move, guarded = moves[0]
        if (
            guarded
            or move.is_corresponding
            or paragraph.upper() != (site.paragraph or "").upper()
            or move.location is None
            or move.location.line <= site.line
            or not move.source
        ):
            return None
        source = self._index.resolve(str(move.source))
        if source is None or not _is_boundary_fed(source, self._fed):
            return None
        if not _holds_losslessly(carrier.spec, source.spec):
            return None  # #758: the MOVE cuts the value it carries
        if self._refills_between(site, move.location.line):
            return None  # #762: the carrier would hold the current record
        if not self._only_written_by(carrier, move.location.line):
            return None
        return source

    def _refills_between(self, site: _CarrierSite, move_line: int) -> bool:
        """True when a READ or RETURN may run after the comparison and before
        the carrying MOVE in the comparison's paragraph -- directly, or in a
        paragraph PERFORMed there. The MOVE would then carry the record just
        read, which the comparison next sees as "the previous" one. A GO TO
        there counts too: on that path the MOVE is skipped, and the carrier
        keeps an older record. Lines are compared inclusively, so a READ
        written on the comparison's or the MOVE's own line is not missed."""
        paragraph = (site.paragraph or "").upper()
        for name, statement, _enclosing in _walk_statements(self._procedure):
            if (name or "").upper() != paragraph:
                continue
            location = getattr(statement, "location", None)
            line = location.line if location is not None else None
            if line is None or not site.line <= line <= move_line:
                continue
            if isinstance(statement, (IOReadStatement, ReturnStatement, GoStatement)):
                return True
            if isinstance(statement, PerformStatement) and self._performs_a_read(
                statement
            ):
                return True
        return False

    def _performs_a_read(self, perform: PerformStatement) -> bool:
        """True when the out-of-line paragraphs *perform* runs (THRU ranges,
        sections, nested PERFORMs) may READ or RETURN, or cannot be found. A
        GO TO out of the range leaves it for code not followed here, so it
        counts as a read; one within it (``GO TO X-EXIT``) does not."""
        if not perform.target_paragraph:
            return False  # inline: its statements are walked in place
        paragraphs = all_paragraphs(self._procedure)
        sections = {
            str(section.section_name or "").upper(): list(section.paragraphs)
            for section in self._procedure.sections
            if not isinstance(section, CobolParagraph)
        }
        pending = [(perform.target_paragraph, perform.thru_paragraph)]
        seen: set[tuple[str, str]] = set()
        while pending:
            first, last = pending.pop()
            key = (str(first).upper(), str(last or "").upper())
            if key in seen:
                continue
            seen.add(key)
            run = _procedure_run(paragraphs, sections, *key)
            if run is None:
                return True  # not found: it may read
            names = {str(p.paragraph_name or "").upper() for p in run}
            for paragraph in run:
                for _name, statement, _enclosing in _walk_list(
                    paragraph.paragraph_name, paragraph.statements, ()
                ):
                    if isinstance(statement, (IOReadStatement, ReturnStatement)):
                        return True
                    if isinstance(statement, GoStatement):
                        targets: list[str | None] = list(
                            statement.target_paragraphs
                        ) or [statement.target_paragraph]
                        if any(str(t or "").upper() not in names for t in targets):
                            return True
                    if isinstance(statement, PerformStatement) and (
                        statement.target_paragraph
                    ):
                        pending.append(
                            (statement.target_paragraph, statement.thru_paragraph)
                        )
        return False

    def _only_written_by(self, carrier: ResolvedField, line: int) -> bool:
        """True when the MOVE at *line* is the one statement that may change
        *carrier*'s value (through it, a group above it, or a level-88 name
        of it), and no REDEFINES touches it."""
        found = self._data_chain(carrier)
        if found is None:
            return False
        segments, chain = found
        if self._redefined(chain):
            return False
        report = self._references()
        writes = 0
        for depth, item in enumerate(chain):
            qualified = " OF ".join(reversed(segments[: depth + 1]))
            entries = report.entries_named(qualified)
            if len(entries) != 1:
                return False
            for ref in entries[0].references:
                if ref.role not in _WRITING_ROLES:
                    continue
                if item is chain[-1] and ref.location.line == line and writes == 0:
                    writes += 1
                    continue
                return False
        for child in getattr(chain[-1], "children", []):
            if isinstance(child, ConditionNameItem):
                for entry in report.entries_named(str(child.name)):
                    if any(r.role in _WRITING_ROLES for r in entry.references):
                        return False
        return writes == 1

    @staticmethod
    def _data_chain(
        resolved: ResolvedField,
    ) -> tuple[list[str], list[Any]] | None:
        """*resolved*'s upper-cased qualified-name segments and the data
        items they name, its 01 record first; None when one is not found."""
        segments = resolved.spec.qualified_name.upper().split(".")
        chain: list[Any] = [resolved.record]
        node: Any = resolved.record
        for name in segments[1:]:
            node = next(
                (
                    child
                    for child in getattr(node, "children", [])
                    if str(getattr(child, "name", "")).upper() == name
                ),
                None,
            )
            if node is None:
                return None
            chain.append(node)
        return segments, chain

    def _redefined(self, chain: list[Any]) -> bool:
        """Whether an item of *chain* redefines another or is redefined."""
        names = {str(item.name).upper() for item in chain}
        if any(getattr(item, "redefines", None) for item in chain):
            return True
        return any(
            str(getattr(item, "redefines", "") or "").upper() in names
            for item in self._ast.traverse_depth_first()
        )


#: The arm id of a loop's entry in `ConstraintReport.loop_entries`: the
#: negated first test, which must hold for the loop to run its body (#534).
LOOP_ENTRY_ARM = "ENTER"

_ADDRESS_OF = re.compile(r"\s*ADDRESS\s+OF\s+", re.IGNORECASE)

#: A loop body's lines, as inclusive ``(first, last)`` ranges.
_LineRanges = list[tuple[int, int]]


class _LoopEntries:
    """The PERFORM loops a statement is reached through that test before
    each pass and may run their body zero times (#534).

    `BranchConstraints.enclosing` holds branch arms only, but the body of an
    inline ``PERFORM ... UNTIL`` / ``VARYING`` / ``TIMES``, and a range such
    a PERFORM runs out of line, is reached only when the loop's first test
    lets it run. Each loop is judged once:

    * ``WITH TEST AFTER``, or a first test that values fixed before the loop
      decide in favour of the body (`_loop_entry.first_test`): nothing to
      pin, no entry;
    * a first test those values decide against the body: an entry with no
      arms and the reason;
    * a test whose parts those values leave undecided all read CICS
      responses that a command before the PERFORM answers (`answered_by`):
      the negated test, read where the PERFORM is (as an IF there would
      be), as the `LOOP_ENTRY_ARM` arm(s), tied to those commands;
    * anything else: no entry, the loop stays unconstrained.

    A field the test reads is fixed when its VALUE clause, or the last
    fixed write (`_fixed_write`) the loop's paragraph makes unconditionally
    before the loop, and every fixed write to it elsewhere are all that may
    set it outside the loop's body; each of those values is tried. The body
    is the inline statements or the range PERFORMed, plus every paragraph
    that only the body transfers to. The flag of a read loop may also be
    set in an AT END clause of a READ of a file the body reads (a priming
    READ): a scenario's fixture gives that file records, so the clause does
    not run before the loop's first test.
    """

    def __init__(
        self,
        carriers: _Carriers,
        procedure: CobolDivision,
        index: ProgramLayoutIndex,
        fed_names: set[str],
    ) -> None:
        self._carriers = carriers
        self._procedure = procedure
        self._index = index
        self._fed = fed_names
        #: ``id()`` of a PERFORM -> its paragraph and enclosing arms.
        self._where: dict[int, tuple[str, tuple[tuple[str, str], ...]]] = {}
        self._judged: dict[int, BranchConstraints | None] = {}
        self._entries: list[BranchConstraints] = []
        self._paragraphs = all_paragraphs(procedure)
        self._sections = {
            str(section.section_name or "").upper(): list(section.paragraphs)
            for section in procedure.sections
            if not isinstance(section, CobolParagraph)
        }
        self._spans: dict[int, tuple[int, int]] | None = None
        self._transfers: list[tuple[int, list[int], Any]] | None = None
        self._statements: dict[int, list[Any]] | None = None
        self._address_names: set[str] | None = None

    def note(
        self, paragraph: str, statement: Any, enclosing: tuple[tuple[str, str], ...]
    ) -> None:
        if isinstance(statement, PerformStatement):
            self._where.setdefault(id(statement), (paragraph or "", tuple(enclosing)))

    def loops_of(self, statement: Any) -> tuple[str, ...]:
        """The entry ids of the inline loops *statement* sits in."""
        found: list[str] = []
        for owner_id, _ in self._carriers._body_chains().get(id(statement), ()):
            owner = self._carriers._owners.get(owner_id)
            if isinstance(owner, PerformStatement) and owner.perform_type != "SIMPLE":
                entry = self._entry(owner)
                if entry is not None:
                    found.append(entry.branch_id)
        return tuple(found)

    def site_loops(self, statement: Any) -> tuple[str, ...]:
        """`loops_of`, then *statement* itself when it is an out-of-line
        PERFORM loop with an entry."""
        loops = self.loops_of(statement)
        if isinstance(statement, PerformStatement) and statement.target_paragraph:
            entry = self._entry(statement)
            if entry is not None:
                loops += (entry.branch_id,)
        return loops

    def entries(self) -> list[BranchConstraints]:
        return sorted(self._entries, key=lambda e: (e.line or 0, e.column or 0))

    def _entry(self, loop: PerformStatement) -> BranchConstraints | None:
        key = id(loop)
        if key not in self._judged:
            self._judged[key] = None
            entry = self._judge(loop)
            self._judged[key] = entry
            if entry is not None:
                self._entries.append(entry)
        return self._judged[key]

    def _judge(self, loop: PerformStatement) -> BranchConstraints | None:
        if loop.perform_type == "SIMPLE" or (loop.test_timing or "").upper() == "AFTER":
            return None
        paragraph, enclosing = self._where.get(id(loop), ("", ()))
        line = loop.location.line if loop.location else None
        entry = BranchConstraints(
            branch_id=_branch_id(paragraph or None, loop.location),
            parent_proc=paragraph or None,
            line=line,
            column=loop.location.column if loop.location else None,
            enclosing=enclosing,
        )
        body = self._body(loop)
        candidates = self._candidates(loop, paragraph, body)
        verdict = first_test(loop, self._index, candidates)
        if verdict is True:
            return None
        if verdict is False:
            entry.unsupported.append(
                f"PERFORM@{line} never runs: its first test is already met with "
                "the values the program starts with, so what it runs is never "
                "reached"
            )
            return entry
        tree = residual_test(loop, self._index, candidates)
        if tree is None or isinstance(tree, bool):
            tests = loop_tests(loop)
            tree = tests[0][2] if len(tests) == 1 else None
        return entry if self._model(loop, entry, paragraph, tree) else None

    def _model(
        self,
        loop: PerformStatement,
        entry: BranchConstraints,
        paragraph: str,
        tree: Any,
    ) -> bool:
        """Register the negated first test *tree* (less the parts the fixed
        fields decide) on *entry*. True only when every conjunct reads a
        CICS response that a command before the PERFORM answers on every
        path to it (`_Carriers.cics_response`). Any other field holds, at
        the first test, storage or a value the data does not pin: a command
        in the body answers only after that test, so pinning its answer
        would decide nothing or lose the arms that need another answer."""
        if len(loop_tests(loop)) != 1 or not isinstance(
            tree, (ConditionalExpression, LogicalExpression)
        ):
            return False
        unsupported: list[str] = []
        site = _CarrierSite(self._carriers, paragraph, entry.line or 0, entry.enclosing)
        variants = _extract_expr(
            tree,
            True,
            self._index,
            self._fed,
            f"PERFORM@{entry.line}",
            unsupported,
            site,
        )
        if not variants or any(
            isinstance(c, CorrelationConstraint) for v in variants for c in v
        ):
            return False
        _register_variants(entry.arms, LOOP_ENTRY_ARM, variants)
        _tag_cics_responses([entry], self._carriers, self._index)
        return bool(entry.arms) and all(
            constraints and all(c.answered_by is not None for c in constraints)
            for constraints in entry.arms.values()
        )

    def _candidates(
        self, loop: PerformStatement, paragraph: str, body: _LineRanges
    ) -> dict[str, list[Any]]:
        """Qualified name -> the values it may hold at *loop*'s first test,
        for each field the loop's tests read that is fixed there."""
        varying: set[str] = set()
        names: list[str] = []
        for variable, _, tree in loop_tests(loop):
            if variable is not None:
                resolved = self._index.resolve(variable)
                if resolved is not None:
                    varying.add(resolved.spec.qualified_name)
            names.extend(_condition_field_names(tree))
        count = times_operand(loop)
        if count is not None:
            names.append(count)
        at_end = self._at_end_writes(body)
        found: dict[str, list[Any]] = {}
        for name in names:
            text = name.strip()
            if _constant_operand(text) or strip_subscripts(text) != text:
                continue
            resolved = self._index.resolve(text)
            if resolved is None:
                continue
            qualified = resolved.spec.qualified_name
            if qualified in varying or qualified in found:
                continue
            values = self._values(resolved, loop, paragraph, body, at_end)
            if values is not None:
                found[qualified] = values
        return found

    def _written_names(self, resolved: ResolvedField) -> list[str] | None:
        """The names a write to *resolved* goes by: the field and each group
        above it (qualified as far as needed), and its level-88s; None when
        its data item is not found."""
        chain_found = self._carriers._data_chain(resolved)
        if chain_found is None:
            return None
        segments, chain = chain_found
        names = [
            " OF ".join(reversed(segments[: depth + 1])) for depth in range(len(chain))
        ]
        names.extend(
            str(child.name)
            for item in chain
            for child in getattr(item, "children", [])
            if isinstance(child, ConditionNameItem)
        )
        return names

    def _values(
        self,
        resolved: ResolvedField,
        loop: PerformStatement,
        paragraph: str,
        body: _LineRanges,
        at_end: dict[int, list[Any]],
    ) -> list[Any] | None:
        carriers = self._carriers
        chain_found = carriers._data_chain(resolved)
        if chain_found is None or loop.location is None:
            return None
        segments, chain = chain_found
        if (
            carriers._redefined(chain)
            or self._implicitly_written(resolved, chain)
            or any(
                isinstance(child, CobolDataItem)
                and not isinstance(child, ConditionNameItem)
                for child in getattr(chain[-1], "children", [])
            )
        ):
            return None
        names = self._written_names(resolved) or []
        qualified = resolved.spec.qualified_name
        start = loop.location.line
        resets = carriers._unconditional_lines(paragraph)
        last_reset: tuple[int, Any] | None = None
        others: list[Any] = []
        for name in names:
            entries = carriers._references().entries_named(name)
            if len(entries) != 1:
                return None
            for ref in entries[0].references:
                line = ref.location.line
                if ref.role not in _WRITING_ROLES or _within(line, body):
                    continue
                if any(
                    written_value(s, qualified, self._index) is not None
                    for s in at_end.get(line, ())
                ):
                    continue
                value = self._fixed_value(line, qualified)
                if value is None:
                    return None
                if line < start and line in resets:
                    if last_reset is None or line > last_reset[0]:
                        last_reset = (line, value)
                else:
                    others.append(value)
        if last_reset is not None:
            return [last_reset[1], *others]
        base = initial_value(qualified, self._index)
        return None if base is None else [base, *others]

    def _implicitly_written(self, resolved: ResolvedField, chain: list[Any]) -> bool:
        """Whether something may change *resolved*'s storage without naming
        it, so the writes the cross-reference lists need not be all that
        set it: a FILE SECTION record (FD or SD: a READ or RETURN fills
        every record of the file), LINKAGE, an EXTERNAL or GLOBAL record,
        or a record any item of which an ADDRESS OF names in a SET or CALL
        (a pointer to one item reaches the rest of its record). Overlapping
        storage (REDEFINES) is ruled out by the caller."""
        if resolved.section not in ("working_storage", "local_storage"):
            return True
        if any(
            getattr(item, "is_external", False) or getattr(item, "is_global", False)
            for item in chain
        ):
            return True
        addressed = self._addressed()
        if not addressed:
            return False
        pending: list[Any] = [chain[0]]
        while pending:
            item = pending.pop()
            if str(getattr(item, "name", "")).upper() in addressed:
                return True
            pending.extend(getattr(item, "children", []))
        return False

    def _addressed(self) -> set[str]:
        """The data names an ``ADDRESS OF`` names anywhere in the program."""
        if self._address_names is None:
            texts: list[str] = []
            for _, statement, _ in _walk_statements(self._procedure):
                if isinstance(statement, SetStatement):
                    groups = [
                        {
                            "targets": statement.targets,
                            "value": statement.value,
                            "value_is_address_of": statement.value_is_address_of,
                        },
                        *statement.groups,
                    ]
                    for group in groups:
                        if statement.targets_are_address_of:
                            texts.extend(str(t) for t in group.get("targets") or [])
                        if group.get("value_is_address_of"):
                            texts.append(str(group.get("value") or ""))
                elif isinstance(statement, CallStatement):
                    texts.extend(
                        _ADDRESS_OF.sub("", parameter.name)
                        for parameter in statement.using_parameters
                        if _ADDRESS_OF.match(parameter.name)
                    )
            self._address_names = {
                bare_item_name(text) for text in texts if text.strip()
            }
        return self._address_names

    def _fixed_value(self, line: int, qualified: str) -> Any:
        """What the one statement on *line*, a fixed write, leaves in the
        field *qualified*; None when the line holds anything else."""
        statements = self._statement_map().get(line, [])
        if len(statements) != 1 or not _fixed_write(statements[0]):
            return None
        return written_value(statements[0], qualified, self._index)

    def _statement_map(self) -> dict[int, list[Any]]:
        """Line -> the statements starting on it."""
        if self._statements is None:
            self._statements = {}
            for _, statement, _ in _walk_statements(self._procedure):
                if statement.location is not None:
                    self._statements.setdefault(statement.location.line, []).append(
                        statement
                    )
        return self._statements

    def _body(self, loop: PerformStatement) -> _LineRanges:
        """The lines *loop*'s body runs: its inline statements, the range it
        PERFORMs, and each paragraph only those transfer to (repeated until
        nothing is added). A range something else transfers to is not part
        of it: what that writes may run before the loop."""
        transfers = self._transfer_list()
        spans = self._span_map()
        ranges: _LineRanges = []
        own: list[int] = []
        if loop.inline_statements and loop.location is not None:
            ranges.append((loop.location.line, self._inline_end(loop)))
        else:
            own = next((ids for _, ids, s in transfers if s is loop), [])
        admitted: set[int] = set()
        grown = True
        while grown:
            grown = False
            wanted = set(own)
            for line, ids, statement in transfers:
                if statement is not loop and _within(line, ranges):
                    wanted.update(ids)
            for paragraph_id in sorted(wanted - admitted):
                if paragraph_id in spans and all(
                    statement is loop or _within(line, ranges)
                    for line, ids, statement in transfers
                    if paragraph_id in ids
                ):
                    admitted.add(paragraph_id)
                    ranges.append(spans[paragraph_id])
                    grown = True
        return ranges

    def _inline_end(self, loop: PerformStatement) -> int:
        """The line before the first statement after the inline *loop*'s
        body: a body statement may go on past the line it starts on."""
        last = self._carriers._body_end(loop)
        later = [line for line in self._statement_map() if line > last]
        return min(later) - 1 if later else 1 << 30

    def _at_end_writes(self, body: _LineRanges) -> dict[int, list[Any]]:
        """Line -> the statements on it in an AT END clause of a READ of a
        file *body* reads, there or in a paragraph it PERFORMs."""
        reach = list(body)
        spans = self._span_map()
        seen: set[int] = set()
        grown = True
        while grown:
            grown = False
            for line, ids, _ in self._transfer_list():
                if not _within(line, reach):
                    continue
                for paragraph_id in ids:
                    if paragraph_id not in seen and paragraph_id in spans:
                        seen.add(paragraph_id)
                        reach.append(spans[paragraph_id])
                        grown = True
        reads = [
            statement
            for _, statement, _ in _walk_statements(self._procedure)
            if isinstance(statement, IOReadStatement)
        ]
        files = {
            str(read.file_name or "").upper()
            for read in reads
            if read.location is not None and _within(read.location.line, reach)
        }
        found: dict[int, list[Any]] = {}
        for read in reads:
            if str(read.file_name or "").upper() not in files:
                continue
            for statement in read.at_end_clause or []:
                if statement.location is not None:
                    found.setdefault(statement.location.line, []).append(statement)
        return found

    def _span_map(self) -> dict[int, tuple[int, int]]:
        """``id()`` of each paragraph -> the lines from its header to the
        next paragraph's."""
        if self._spans is None:
            starts = [
                (id(paragraph), paragraph.location.line)
                for paragraph in self._paragraphs
                if paragraph.location is not None
            ]
            self._spans = {
                key: (
                    start,
                    starts[at + 1][1] - 1 if at + 1 < len(starts) else 1 << 30,
                )
                for at, (key, start) in enumerate(starts)
            }
        return self._spans

    def _transfer_list(self) -> list[tuple[int, list[int], Any]]:
        """``(line, paragraph ids, statement)`` of every out-of-line PERFORM
        and GO TO, with the paragraphs it may run first; a target not found
        runs none."""
        if self._transfers is None:
            transfers: list[tuple[int, list[int], Any]] = []
            for _, statement, _ in _walk_statements(self._procedure):
                if statement.location is None:
                    continue
                pairs: list[tuple[str, str]] = []
                if (
                    isinstance(statement, PerformStatement)
                    and statement.target_paragraph
                ):
                    pairs = [
                        (
                            str(statement.target_paragraph).upper(),
                            str(statement.thru_paragraph or "").upper(),
                        )
                    ]
                elif isinstance(statement, GoStatement):
                    targets: list[str | None] = list(statement.target_paragraphs) or [
                        statement.target_paragraph
                    ]
                    pairs = [(str(t).upper(), "") for t in targets if t]
                ids: list[int] = []
                for first, last in pairs:
                    run = _procedure_run(self._paragraphs, self._sections, first, last)
                    ids.extend(id(paragraph) for paragraph in run or [])
                if pairs:
                    transfers.append((statement.location.line, ids, statement))
            self._transfers = transfers
        return self._transfers


def _within(line: int, ranges: _LineRanges) -> bool:
    return any(first <= line <= last for first, last in ranges)


def _constant_operand(text: str) -> bool:
    """Whether *text* is a literal, a figurative constant or a translator
    function such as ``DFHRESP(NORMAL)``: nothing the program writes."""
    return (
        is_translator_function(text)
        or _figurative_name(text) is not None
        or _is_literal_operand(text)
    )


def _fixed_write(statement: Any) -> bool:
    """Whether *statement* writes only fixed values to whole items: a
    ``MOVE`` of a literal or figurative constant, ``SET`` ... ``TO TRUE`` /
    ``FALSE`` / a literal, or an ``INITIALIZE`` replacing only with
    literals. A value copied from a data item may come from an earlier
    command's answer, and a reference-modified target keeps the rest of
    the item's earlier value."""
    targets = list(getattr(statement, "targets", None) or ())
    if isinstance(statement, SetStatement):
        targets += [t for group in statement.groups for t in group["targets"]]
    if any(":" in str(target) for target in targets):
        return False
    if isinstance(statement, MoveStatement):
        return not statement.is_corresponding and _constant_operand(
            str(statement.source or "")
        )
    if isinstance(statement, SetStatement):
        groups = [
            {
                "set_type": statement.set_type,
                "value": statement.value,
                "value_is_address_of": statement.value_is_address_of,
            },
            *statement.groups,
        ]
        return not statement.targets_are_address_of and all(
            not group.get("value_is_address_of")
            and not group.get("value_is_entry")
            and (
                str(group.get("set_type") or "").upper() in ("TRUE", "FALSE")
                or (
                    str(group.get("set_type") or "").upper() == "TO"
                    and _constant_operand(str(group.get("value") or ""))
                )
            )
            for group in groups
        )
    if isinstance(statement, InitializeStatement):
        return all(
            _constant_operand(str(clause.get("by_value") or ""))
            for clause in statement.replacing_clauses
        )
    return False


def _varies_from_constants(loop: PerformStatement) -> bool:
    """Whether every ``VARYING`` / ``AFTER`` of *loop* starts from a
    constant, so the value it gives before the first pass is fixed."""
    clauses = [loop.varying_clause, *loop.after_clauses] if loop.varying_clause else []
    return all(_constant_operand(str(c.get("from_value") or "")) for c in clauses)


def _procedure_run(
    paragraphs: list[CobolParagraph],
    sections: dict[str, list[CobolParagraph]],
    first: str,
    last: str,
) -> list[CobolParagraph] | None:
    """The paragraphs ``PERFORM first [THRU last]`` runs, in source order, or
    None when a name is not found."""

    def span(name: str) -> tuple[int, int] | None:
        if name in sections:
            members = sections[name]
            if not members:
                return None
            ids = [id(p) for p in paragraphs]
            if id(members[0]) not in ids or id(members[-1]) not in ids:
                return None
            return ids.index(id(members[0])), ids.index(id(members[-1]))
        for at, paragraph in enumerate(paragraphs):
            if str(paragraph.paragraph_name or "").upper() == name:
                return at, at
        return None

    start = span(first)
    end = span(last) if last else start
    if start is None or end is None or end[1] < start[0]:
        return None
    return paragraphs[start[0] : end[1] + 1]


def _holds_losslessly(carrier: Any, source: Any) -> bool:
    """True when a MOVE of *source* into *carrier* keeps its whole value, so
    the carrier can stand for the previous record's field (#758): the same
    kind of item, at least as many digits on each side of the decimal point
    (and a sign when the source has one), or at least as many characters."""
    numeric = str(FieldCategory.NUMERIC)
    kinds = {str(carrier.category), str(source.category)}
    if str(source.category) == numeric:
        return (
            str(carrier.category) == numeric
            and (carrier.integer_digits or 0) >= (source.integer_digits or 0)
            and (carrier.decimal_digits or 0) >= (source.decimal_digits or 0)
            and (bool(carrier.is_signed) or not source.is_signed)
        )
    texts = {str(FieldCategory.ALPHANUMERIC), str(FieldCategory.ALPHABETIC)}
    if kinds <= texts or kinds == {str(FieldCategory.NATIONAL)}:
        if (
            str(carrier.category)
            == str(FieldCategory.ALPHABETIC)
            != str(source.category)
        ):
            return False
        if getattr(carrier, "justified", False) and carrier.size != source.size:
            return False
        return bool(carrier.size) and carrier.size >= (source.size or 0)
    return False


#: ``DFHRESP(condition)`` values (the EIBRESP code the CICS translator
#: substitutes), for a comparison of a RESP field against one.
_DFHRESP_VALUES: dict[str, int] = {
    "NORMAL": 0,
    "ERROR": 1,
    "RDATT": 2,
    "WRBRK": 3,
    "EOF": 4,
    "EODS": 5,
    "EOC": 6,
    "INBFMH": 7,
    "ENDINPT": 8,
    "NONVAL": 9,
    "NOSTART": 10,
    "TERMIDERR": 11,
    "FILENOTFOUND": 12,
    "DSIDERR": 12,
    "NOTFND": 13,
    "DUPREC": 14,
    "DUPKEY": 15,
    "INVREQ": 16,
    "IOERR": 17,
    "NOSPACE": 18,
    "NOTOPEN": 19,
    "ENDFILE": 20,
    "ILLOGIC": 21,
    "LENGERR": 22,
    "QZERO": 23,
    "SIGNAL": 24,
    "QBUSY": 25,
    "ITEMERR": 26,
    "PGMIDERR": 27,
    "TRANSIDERR": 28,
    "ENDDATA": 29,
    "EXPIRED": 31,
    "MAPFAIL": 36,
    "INVMPSZ": 38,
    "QIDERR": 44,
    "SYSIDERR": 53,
    "NOTAUTH": 70,
    "DISABLED": 84,
}
_DFHRESP_RE = re.compile(r"^DFHRESP\s*\(\s*([A-Z0-9]+)\s*\)$", re.IGNORECASE)


def _fold_cics_value(text: str) -> str:
    """``DFHRESP(NOTFND)`` as the number the CICS translator puts there."""
    match = _DFHRESP_RE.match(text.strip())
    if match is None:
        return text
    value = _DFHRESP_VALUES.get(match.group(1).upper())
    return text if value is None else str(value)


#: xref roles that never change the referenced item.
_READ_ONLY_ROLES = frozenset({"read", "condition", "subscript"})


_TWO_CHAR_LITERAL_RE = re.compile(r"""^(['"])(.{2})\1$""")


class _StatusTestCollector:
    """Collects two-character status literals tested against each data item."""

    def __init__(self, index: ProgramLayoutIndex) -> None:
        self._index = index
        self.found: dict[str, set[str]] = {}

    def _leaf(self, name: str) -> str | None:
        resolved = self._index.resolve(name.strip())
        if resolved is None:
            return None
        return resolved.spec.qualified_name.upper().rsplit(".", 1)[-1]

    def add_literal(self, name: str, literal: object) -> None:
        match = _TWO_CHAR_LITERAL_RE.match(str(literal or "").strip())
        target = self._leaf(name) if name else None
        if match and target:
            self.found.setdefault(target, set()).add(match.group(2))

    def add_condition_name(self, name: str) -> None:
        values = self._index.condition_values(name.strip())
        target = self._leaf(name)
        if values and target:
            self.found.setdefault(target, set()).update(
                str(v) for v in values if len(str(v)) == 2
            )

    def add_text(self, text: str) -> None:
        match = _RELATIONAL_TEXT_RE.match(text.strip())
        if match:
            self.add_literal(match.group(1), match.group(3).strip())
        elif _BARE_IDENTIFIER_RE.match(text.strip()):
            self.add_condition_name(text)

    def collect_evaluate(self, statement: EvaluateStatement) -> None:
        subjects = statement.subjects
        subject = subjects[0] if len(subjects) == 1 else None
        is_true = isinstance(subject, str) and subject.strip().upper() == "TRUE"
        for when in statement.when_clauses:
            for selector in when.selectors:
                if not isinstance(selector, dict):
                    continue
                if is_true and selector.get("type") == "Literal":
                    self.add_condition_name(str(selector.get("value", "")))
                elif is_true and selector.get("type") == "Condition":
                    self.add_text(str(selector.get("text", "")))
                elif isinstance(subject, str) and selector.get("type") == "Literal":
                    value = str(selector.get("value", ""))
                    if selector.get("quoted"):
                        value = f"'{value}'"
                    self.add_literal(subject, value)


def _status_tests(
    ast: CobolProgram, procedure: Any, index: ProgramLayoutIndex
) -> dict[str, list[str]]:
    """Every two-character literal each data item is compared with, and
    the VALUEs of each condition-name tested, by the item's uppercased
    leaf name (`ConstraintReport.status_tests`). Collected from IF and
    PERFORM UNTIL comparisons and from EVALUATE subjects and selectors."""
    collector = _StatusTestCollector(index)
    for expr in ast.find_all_by_type("ConditionalExpression"):
        if not isinstance(expr, ConditionalExpression):
            continue
        left = expr.left_operand if isinstance(expr.left_operand, str) else ""
        if expr.operator == "CONDITION_NAME" and left:
            collector.add_condition_name(left)
        elif left:
            collector.add_literal(left, expr.right_operand)
    for _, statement, _ in _walk_statements(procedure):
        if isinstance(statement, EvaluateStatement):
            collector.collect_evaluate(statement)
    return {name: sorted(codes) for name, codes in collector.found.items()}


def _redefined_names(index: ProgramLayoutIndex) -> set[str]:
    """Upper-cased names of every data item that carries a REDEFINES clause or
    is the target of one."""
    names: set[str] = set()
    stack = list(index.records())
    while stack:
        item = stack.pop()
        redef = getattr(item, "redefines", None)
        if redef:
            names.add(str(redef).upper())
            if getattr(item, "name", None):
                names.add(str(item.name).upper())
        for child in getattr(item, "children", []):
            if hasattr(child, "redefines"):
                stack.append(child)
    return names


def _has_redefines_alias(resolved: ResolvedField, redefined: set[str]) -> bool:
    """True when *resolved* or any ancestor up to its 01 record redefines
    another item or is itself redefined by another item."""
    if resolved.spec.redefines:
        return True
    names = {part.upper() for part in (*resolved.spec.path, resolved.spec.name)}
    names.add(resolved.record.name.upper())
    return bool(names & redefined)


def _written_condition_parents(
    index: ProgramLayoutIndex, changed: set[str]
) -> set[str]:
    """Upper-cased names of data items that own a level-88 condition name in
    *changed* (e.g. via ``SET cond-name TO TRUE``)."""
    parents: set[str] = set()
    stack = list(index.records())
    while stack:
        item = stack.pop()
        for child in getattr(item, "children", []):
            is_cond = (
                getattr(child, "node_type", None) == "ConditionNameItem"
                or getattr(child, "level", None) == 88
            )
            if is_cond:
                cond_name = str(getattr(child, "name", "") or "").upper()
                if cond_name in changed and getattr(item, "name", None):
                    parents.add(str(item.name).upper())
            elif hasattr(child, "children"):
                stack.append(child)
    return parents


def _named_constants(ctx: ProgramContext, index: ProgramLayoutIndex) -> dict[str, str]:
    """``{qualified name: VALUE literal}`` of every WORKING-STORAGE
    elementary item with a literal VALUE that nothing in the program writes,
    neither the item nor a group above it (a MOVE to the group, a READ INTO
    it, an INITIALIZE, a CALL that may change it all count as writes)."""
    try:
        entries = ctx.xref.entries
    except Exception:  # noqa: BLE001 - best effort: no constants
        logger.debug("no cross-reference entries; no named constants", exc_info=True)
        return {}
    changed = {
        entry.name.upper()
        for entry in entries
        if any(ref.role not in _READ_ONLY_ROLES for ref in entry.references)
    }
    changed |= _written_condition_parents(index, changed)
    redefined = _redefined_names(index)
    constants: dict[str, str] = {}
    for entry in entries:
        if entry.section != "WORKING-STORAGE" or entry.level in (None, 66, 88):
            continue
        resolved = index.resolve(entry.name)
        if resolved is None or resolved.section != "working_storage":
            continue
        spec = resolved.spec
        if (
            _has_redefines_alias(resolved, redefined)
            or spec.subscripts
            or not spec.value_clause
        ):
            continue
        if any(part.upper() in changed for part in (*spec.path, spec.name)):
            continue
        if resolved.record.name.upper() in changed:
            continue
        value = str(spec.value_clause).strip()
        if not _is_literal_operand(value) or _figurative_name(value) is not None:
            continue
        constants[spec.qualified_name.upper()] = value
    return constants


def _constant_of(resolved: ResolvedField, index: ProgramLayoutIndex) -> str | None:
    return index.named_constants.get(resolved.spec.qualified_name.upper())


def _boundary_fed_names(report: BoundaryReport) -> set[str]:
    fed: set[str] = set()
    for boundary in report.boundaries:
        if boundary.direction in ("IN", "BIDIRECTIONAL"):
            fed.update(name.upper() for name in boundary.record_names)
        for arg in boundary.call_args:
            if arg.direction in ("IN", "BIDIRECTIONAL"):
                # ``ADDRESS OF X`` feeds X; constants feed nothing (#582).
                data_name = call_argument_data_name(arg.name)
                if data_name is not None:
                    fed.add(data_name.upper())
    return fed


def _is_boundary_fed(resolved: ResolvedField, fed_names: set[str]) -> bool:
    return (
        resolved.record.name.upper() in fed_names
        or resolved.spec.name.upper() in fed_names
        or resolved.spec.qualified_name.upper() in fed_names
    )


def _figurative_name(text: str) -> str | None:
    upper = text.strip().upper()
    return upper if upper in _FIGURATIVE_NAMES else None


def _strip_quotes(text: str) -> str:
    # Delimiters off and doubled delimiters collapsed: `IF X = '"'` reaches
    # here as `""""` (see `quote_literal`) and means the one character `"`.
    # A typed literal stands for its decoded characters: `X'0000'` is two
    # bytes, `X'C1'` one (#331).
    typed = typed_literal_content(text)
    if typed is not None:
        return typed
    return unquote_literal(text)


#: A sign the lexer emitted as its own token, so ``-5`` reaches us as
#: ``- 5``.  Collapsed before a value is stored on a constraint: the solver
#: parses it with ``Decimal``, which rejects the spaced form -- and used to
#: drop the whole constraint on the floor when it did.
_SIGN_SPACE_RE = re.compile(r"^([+-])\s+")


def _literal_value(text: str) -> str:
    """The comparison value to store for a literal operand: quotes stripped,
    a detached sign reattached (``- 5`` -> ``-5``)."""
    return _SIGN_SPACE_RE.sub(r"\1", _strip_quotes(text))


def _is_quoted_text(text: str) -> bool:
    """Whether operand *text*, as written, is an alphanumeric literal."""
    t = text.strip()
    return (len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'") or is_quoted_literal(t)


def _literal_constraint(
    field_ref: ResolvedField,
    op: str,
    value: str,
    origin: str,
    unsupported: list[str],
    *,
    quoted: bool,
) -> FieldConstraint | None:
    """``field_ref op value`` for a literal *value* (quotes already off).

    A numeric field compared with a quoted literal is a character
    comparison in COBOL, not a numeric one (#441): the constraint carries
    ``quoted`` so the solver and self-verification compare the field's
    zero-padded digits with the space-padded literal. Modeled for an
    unsigned integer DISPLAY field, and for an ordering only when the
    literal is the field's own width in digits (otherwise the answer
    depends on the collating sequence); anything else is reported.
    """
    spec = field_ref.spec
    if not quoted or spec.category is not FieldCategory.NUMERIC:
        return FieldConstraint(field_ref, op, (value,), origin, negated=False)
    described = f"{spec.qualified_name} (PIC {spec.picture}) {op} {value!r}"
    if (
        (spec.usage or "DISPLAY").upper() != "DISPLAY"
        or spec.decimal_digits
        or spec.is_signed
        or "P" in (spec.picture or "").upper()
    ):
        unsupported.append(
            f"{origin}: numeric field compared with an alphanumeric literal, "
            f"a character comparison modeled only for an unsigned integer "
            f"DISPLAY field (a signed one compares by the ZWB compiler "
            f"option): {described}"
        )
        return None
    constraint = FieldConstraint(field_ref, op, (value,), origin, False, quoted=True)
    if op not in ("eq", "ne") and character_digits(constraint) is None:
        unsupported.append(
            f"{origin}: numeric field ordered against an alphanumeric literal "
            f"of another width, which depends on the collating sequence: "
            f"{described}"
        )
        return None
    return constraint


#: A numeric literal as the operand text actually reaches us.  The sign is
#: its own token upstream, so ``-45`` arrives as ``- 45`` -- the whitespace
#: is not optional politeness, it is the shape of the input.
_NUMERIC_LITERAL_RE = re.compile(r"^[+-]?\s*\d+(?:\.\d+)?$")


def _is_literal_operand(text: str, *, quoted: bool = True) -> bool:
    """Whether *text* is a literal rather than a reference to a data item.

    The one thing standing between a comparison and a fabricated constraint.
    Everything that is not a literal here -- a bare data name, a subscripted
    table reference like ``WS-E ( IDX )``, an arithmetic expression -- names a
    *value the program computes*, which this extractor has no way to know.
    Using such text as though it were the compared-against value produces a
    constraint the program never expressed: a witness solved against it can
    never reach the branch, and the arm is nonetheless counted as targeted.

    *quoted* says whether the caller's operand text still carries its quotes,
    because that decides how much can be told about it:

    * ``True`` -- an ``IF``'s :class:`ConditionalExpression` operand, which
      reaches us as written (``'AB'``, ``123``, ``- 45``).  The test is a
      whitelist: quoted, or numeric.  A literal form not on it is reported as
      unsupported -- a visible, fixable gap rather than a silent value.
    * ``False`` -- ``SEARCH WHEN`` and ``EVALUATE TRUE`` selector *text*.
      The parsers re-quote a string literal in it, and a quoted operand is
      a character comparison there as in an IF (`_literal_constraint`).
      Only what cannot be a literal at all is rejected: parentheses or
      internal whitespace, i.e. a subscript or an expression.  A bare word
      stays admissible, and the caller has already ruled out the ones that
      resolve to real data items.

    ``ALL 'X'`` is excluded either way, on purpose: it is a literal, but it
    denotes the character repeated to the receiving field's width, and
    modelling it as the one-character value ``X`` would be its own quiet
    wrong answer.
    """
    t = text.strip()
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'":
        return True
    if is_quoted_literal(t):
        # A typed literal: `X'00'`, `Z'AB'` (#331).
        return True
    if _NUMERIC_LITERAL_RE.match(t):
        return True
    if quoted:
        return False
    return not ("(" in t or ")" in t or any(ch.isspace() for ch in t))


# -- PERFORM UNTIL / EOF-flag pattern -----------------------------------------


def _collect_eof_flags(ast: CobolProgram) -> dict[str, list[str | None]]:
    """Map an UPPERCASED field name to the file name(s) of every READ whose
    ``AT END`` clause MOVEs to that field -- the idiom a ``PERFORM UNTIL``
    testing the same field relies on to know when to stop reading."""
    flags: dict[str, list[str | None]] = {}
    for statement in own_statements(ast):
        if not isinstance(statement, IOReadStatement) or not statement.at_end_clause:
            continue
        for body_stmt in statement.at_end_clause:
            if isinstance(body_stmt, MoveStatement):
                for target in body_stmt.targets:
                    flags.setdefault(target.upper(), []).append(statement.file_name)
    return flags


def _find_read_boundary_ref(
    report: BoundaryReport, file_name: str | None
) -> BoundaryRef | None:
    if not file_name:
        return None
    key = file_name.upper()
    for boundary in report.boundaries:
        if boundary.ref.category == "READ" and boundary.ref.key == key:
            return boundary.ref
    return None


# -- statement walk (paragraph-aware) -----------------------------------------


def _name_key(name: str, index: ProgramLayoutIndex) -> str:
    """One spelling for a data name (its qualified name when it resolves),
    so `SET WS-EOF TO TRUE` and `UNTIL WS-EOF` meet."""
    text = str(name or "").strip()
    base = text.split("(", 1)[0].strip()
    try:
        resolved = index.resolve(base)
    except Exception:
        logger.debug("cannot resolve %s", base, exc_info=True)
        resolved = None
    if resolved is not None:
        return resolved.spec.qualified_name.upper()
    return base.upper()


def _until_keys(procedure: CobolDivision, index: ProgramLayoutIndex) -> set[str]:
    keys: set[str] = set()
    for _paragraph, statement, _enclosing in _walk_statements(procedure):
        if not isinstance(statement, PerformStatement):
            continue
        until = statement.until_condition
        if until is None:
            continue
        tree = getattr(until, "condition_tree", None) or until
        for name in _condition_field_names(tree):
            keys.add(_name_key(name, index))
    return keys


def _statements_end(
    statements: list[Any], until: set[str], index: ProgramLayoutIndex
) -> bool:
    """Whether running `statements` may end the run or a loop: a STOP RUN,
    GOBACK or EXEC CICS RETURN / XCTL / ABEND, or a MOVE/SET to an item a
    loop's UNTIL tests, anywhere in them (a nested arm included -- merging
    is refused on "may")."""
    for statement in statements or []:
        if isinstance(statement, GobackStatement) or cics_exit_kind(statement):
            return True
        if isinstance(statement, StopStatement) and (
            str(getattr(statement, "stop_type", "") or "").upper() == "RUN"
        ):
            return True
        if isinstance(statement, (MoveStatement, SetStatement)):
            if any(_name_key(t, index) in until for t in statement.targets or []):
                return True
        for _arm, nested in _nested_statement_lists(statement):
            if _statements_end(nested, until, index):
                return True
    return False


def _mark_ending_arms(
    report: ConstraintReport, procedure: CobolDivision, index: ProgramLayoutIndex
) -> None:
    """Fill `BranchConstraints.ending_arms` for every IF/EVALUATE."""
    until = _until_keys(procedure, index)
    by_position = {(b.line, b.column): b for b in report.branches}
    for _paragraph, statement, _enclosing in _walk_statements(procedure):
        if not isinstance(statement, (IfStatement, EvaluateStatement)):
            continue
        location = statement.location
        branch = by_position.get(
            (location.line, location.column) if location else (None, None)
        )
        if branch is None:
            continue
        ending = {
            arm
            for arm, nested in _nested_statement_lists(statement)
            if arm is not None and _statements_end(nested, until, index)
        }
        if ending:
            branch.ending_arms = frozenset(ending)


def _nested_statement_lists(statement: Any) -> list[tuple[str | None, list[Any]]]:
    """Every nested statement list, paired with the ARM-ID it sits under when
    that nesting is a modeled branch arm (`None` otherwise).

    The arm id is what lets `_walk_list` build each statement's enclosing
    path, so a nested branch's scenario can carry the conditions that must
    hold for its own arm to be reached at all. The ids match the ones
    `_extract_if`/`_extract_evaluate`/`_extract_search` register in
    `BranchConstraints.arms`, since the path is joined back to those arms by
    `(branch_id, arm_id)`.

    A non-branch nesting (`AT END`, `ON EXCEPTION`, an inline `PERFORM`
    body) contributes no arm: it IS a path condition in the general sense,
    but this module does not model those as branch arms, and inventing an
    id for one would produce a path entry nothing could ever join to.
    """
    group_of: dict[int, int] = {}
    if isinstance(statement, EvaluateStatement):
        # A stacked WHEN stack is one arm, owned by its last clause.
        for index, group in enumerate(statement.when_groups(), start=1):
            group_of[id(group[-1])] = index
    arm_bearing = next(
        (
            mapping
            for cls, mapping in _ARM_BEARING_ATTRS.items()
            if isinstance(statement, cls)
        ),
        {},
    )
    lists: list[tuple[str | None, list[Any]]] = []
    for body in iter_clause_bodies(statement):
        arm_id: str | None
        if body.attr == ClauseAttr.THEN:
            arm_id = "THEN"
        elif body.attr == ClauseAttr.ELSE:
            arm_id = "ELSE"
        elif body.attr == ClauseAttr.DEFAULT_WHEN:
            arm_id = "WHEN_OTHER"
        elif body.attr == ClauseAttr.WHEN_CLAUSES:
            if isinstance(statement, EvaluateStatement):
                group_index = group_of.get(id(body.clause))
                arm_id = f"WHEN_{group_index}" if group_index is not None else None
            else:
                arm_id = f"WHEN_{body.position}"
        else:
            arm_id = arm_bearing.get(body.attr)
        lists.append((arm_id, body.statements))
    return lists


#: Nested statement lists that ARE a modeled branch arm despite living on a
#: handler attribute rather than in a `when_clauses` list.
#: Only SEARCH's `AT END` qualifies today: `_extract_search` registers an
#: `arms["AT_END"]` entry for it, so a statement nested under it does have an
#: enclosing path condition to join to. Without this, that statement's
#: `enclosing` chain silently omits the SEARCH -- and a scenario for a branch
#: inside it could be reported "verified" without its data establishing that
#: the table search found nothing.
_ARM_BEARING_ATTRS: dict[type, dict[str, str]] = {
    SearchStatement: {ClauseAttr.AT_END: "AT_END"}
}


def _walk_statements(
    procedure_division: CobolDivision,
    *,
    guards: bool = False,
    transparent: Any = None,
) -> Any:
    for paragraph in all_paragraphs(procedure_division):
        yield from _walk_list(
            paragraph.paragraph_name,
            paragraph.statements,
            (),
            guards=guards,
            transparent=transparent,
        )


#: The value a status register holds when the operation succeeded, by the
#: register's upper-cased leaf name. FILE STATUS fields are added per
#: program (:class:`_StatusGuards`).
_SUCCESS_STATUS: dict[str, str] = {"SQLCODE": "0", "SQLSTATE": "00000"}
_FILE_STATUS_SUCCESS = "00"


class _StatusGuards:
    """Which early-exit guards a run with no injected failure passes.

    ``IF NOT FS-OK GOBACK END-IF`` after an OPEN, ``IF SQLCODE NOT = 0 GO TO
    9000-ERR END-IF`` after a SELECT: the guard tests a status register no
    fixture row feeds, so its staying arm has no field constraint and every
    scenario below it was reported unverified ("enclosing arm ... has no
    modeled constraints"). But a boundary mock returns success unless a
    scenario injects a failure (the error-status and file-status families
    do that on purpose), so the guard's staying arm *is* the one the data
    takes -- when the condition, evaluated with the register at its success
    value, picks that arm. Such a guard is left out of the path chain.
    Anything the evaluator cannot decide keeps the guard in, as before.
    """

    def __init__(self, boundary_report: Any, index: ProgramLayoutIndex) -> None:
        self.index = index
        self.success = dict(_SUCCESS_STATUS)
        for boundary in getattr(boundary_report, "boundaries", ()):
            status = getattr(boundary, "status_field", None)
            if status:
                name = bare_item_name(status).upper()
                self.success.setdefault(name, _FILE_STATUS_SUCCESS)

    def passes_on_success(self, statement: Any, arm_id: str) -> bool:
        if not isinstance(statement, IfStatement) or arm_id not in ("THEN", "ELSE"):
            return False
        taken = self._evaluate(statement.condition)
        if taken is None:
            return False
        return taken == (arm_id == "THEN")

    def _register(self, name: str) -> tuple[str, str] | None:
        """``(register, success value)`` for a data name that is a status
        register (or a field of one, or an 88 under one)."""
        bare = bare_item_name(name).upper()
        if bare in self.success:
            return bare, self.success[bare]
        resolved = self.index.resolve(name)
        if resolved is None:
            return None
        for part in (*resolved.spec.path, resolved.spec.name):
            if part.upper() in self.success:
                return part.upper(), self.success[part.upper()]
        return None

    def _evaluate_logical(self, expr: LogicalExpression) -> bool | None:
        if expr.operator == "NOT":
            inner = self._evaluate(expr.left_condition)
            return None if inner is None else not inner
        left = self._evaluate(expr.left_condition)
        right = self._evaluate(expr.right_condition)
        if left is None or right is None:
            return None
        if expr.operator == "AND":
            return left and right
        if expr.operator == "OR":
            return left or right
        return None

    def _evaluate_comparison(
        self, expr: ConditionalExpression, operand: str
    ) -> bool | None:
        register = self._register(operand)
        right_operand = expr.right_operand
        if register is None or not isinstance(right_operand, str):
            return None
        literal = right_operand.strip()
        if is_quoted_literal(literal):
            literal = unquote_literal(literal)
        elif not re.fullmatch(r"[+-]?\d+", literal):
            return None
        value = register[1]
        if register[0] == "SQLCODE":
            if not re.fullmatch(r"[+-]?\d+", literal):
                return None
            ordering = int(value) - int(literal)
        else:
            ordering = (value > literal) - (value < literal)
        return {
            "EQUAL": ordering == 0,
            "NOT_EQUAL": ordering != 0,
            "GREATER": ordering > 0,
            "LESS": ordering < 0,
            "GREATER_OR_EQUAL": ordering >= 0,
            "LESS_OR_EQUAL": ordering <= 0,
        }.get(expr.operator)

    def _evaluate(self, expr: Any) -> bool | None:
        if isinstance(expr, LogicalExpression):
            return self._evaluate_logical(expr)
        if not isinstance(expr, ConditionalExpression):
            return None
        operand = expr.left_operand if isinstance(expr.left_operand, str) else None
        if not operand:
            return None
        if expr.operator == "CONDITION_NAME":
            values = self.index.condition_values(operand)
            register = self._register(operand)
            if values is None or register is None:
                return None
            if len(register[1]) != 2:
                return None  # 88s under SQLCODE / SQLSTATE: not modeled
            return register[1] in {str(v) for v in values}
        return self._evaluate_comparison(expr, operand)


class _DerivedFlags:
    """Program flags whose value a guard tests, rewritten as the condition
    that sets them (2026-11-13 root-cause table, O6).

    ``PERFORM 1000-CHECK`` with ``IF IN-CODE = SPACES MOVE 'Y' TO WS-ERR``,
    then ``IF WS-ERR = 'Y' GOBACK``: no fixture row feeds WS-ERR, so the
    guard's staying arm had no constraint and every scenario below it was
    unverified. When the flag is set in exactly one place, that place is
    one arm of one IF (nothing else enclosing it), and the flag otherwise
    keeps its VALUE, the flag holds the set value exactly when that IF's
    condition picked the arm -- so the guard is extracted as that condition
    (``IN-CODE = SPACES``), which the rows do feed.

    "Exact by construction, or absent": a flag is used only when all of
    these hold, otherwise the guard stays as before --

    * it is not boundary-fed, has a VALUE, and does not REDEFINE;
    * the only statement writing it (or one of its level-88 names, or a
      group above it) is one ``MOVE literal TO it`` or ``SET name-88 TO
      TRUE`` whose value differs from the VALUE;
    * that statement's only enclosing arm is the THEN or ELSE of an IF;
    * the guard's condition tests nothing but the flag.

    Assumed, not checked: the setting IF runs before the guard, on the same
    record (the check paragraph is PERFORMed first, as in the usual shape).
    """

    def __init__(
        self,
        procedure: CobolDivision,
        index: ProgramLayoutIndex,
        fed_names: set[str],
    ) -> None:
        self._index = index
        #: qualified flag name -> (VALUE, set value, setting IF's condition,
        #: set in its ELSE).
        self.flags: dict[str, tuple[str, str, Any, bool]] = {}
        ifs: dict[str, IfStatement] = {}
        writes: dict[str, list[tuple[Any, str, tuple[tuple[str, str], ...]]]] = {}
        unresolved: set[str] = set()
        for paragraph, statement, enclosing in _walk_statements(procedure):
            if isinstance(statement, IfStatement):
                ifs[_branch_id(paragraph, statement.location)] = statement
            for target in _write_targets(statement):
                resolved = index.resolve(str(target))
                if resolved is None:
                    unresolved.add(bare_item_name(str(target)).upper())
                    continue
                writes.setdefault(resolved.spec.qualified_name.upper(), []).append(
                    (statement, str(target), tuple(enclosing))
                )
        redefined = _redefined_names(index)
        for qualified, sites in writes.items():
            if len(sites) != 1:
                continue
            statement, target, enclosing = sites[0]
            if len(enclosing) != 1 or enclosing[0][1] not in ("THEN", "ELSE"):
                continue
            setting_if = ifs.get(enclosing[0][0])
            resolved = index.resolve(target)
            if setting_if is None or resolved is None:
                continue
            spec = resolved.spec
            if (
                _is_boundary_fed(resolved, fed_names)
                or _has_redefines_alias(resolved, redefined)
                or {part.upper() for part in spec.path[:-1]} & unresolved
            ):
                continue
            initial = _flag_literal(spec.value_clause)
            value = self._written_value(statement, target)
            if initial is None or value is None or _same_value(initial, value):
                continue
            self.flags[qualified] = (
                initial,
                value,
                setting_if.condition,
                enclosing[0][1] == "ELSE",
            )

    def _written_value(self, statement: Any, target: str) -> str | None:
        if isinstance(statement, MoveStatement):
            if len(statement.targets) != 1 or statement.is_corresponding:
                return None
            return _flag_literal(statement.source)
        if isinstance(statement, SetStatement) and statement.set_type == "TRUE":
            values = self._index.condition_values(target)
            if values is not None and len(values) == 1:
                return str(values[0])
        return None

    def rewrite(self, condition: Any) -> tuple[Any, bool] | None:
        """``(condition, negate)`` to extract in place of *condition* when it
        tests a derived flag, else None."""
        flag = self._flag_of(condition)
        if flag is None:
            return None
        initial, value, setting, in_else = self.flags[flag]
        when_set = self._evaluate(condition, value)
        when_initial = self._evaluate(condition, initial)
        if when_set is None or when_initial is None or when_set == when_initial:
            return None
        # True when the flag was set: the setting arm's condition.
        return setting, in_else if when_set else not in_else

    def _flag_of(self, expr: Any) -> str | None:
        while isinstance(expr, LogicalExpression) and expr.operator == "NOT":
            expr = expr.left_condition
        if not isinstance(expr, ConditionalExpression) or not isinstance(
            expr.left_operand, str
        ):
            return None
        resolved = self._index.resolve(expr.left_operand)
        if resolved is None:
            return None
        qualified = resolved.spec.qualified_name.upper()
        return qualified if qualified in self.flags else None

    def _evaluate(self, expr: Any, value: str) -> bool | None:
        if isinstance(expr, LogicalExpression):
            if expr.operator != "NOT":
                return None
            inner = self._evaluate(expr.left_condition, value)
            return None if inner is None else not inner
        if not isinstance(expr, ConditionalExpression):
            return None
        if expr.operator == "CONDITION_NAME":
            values = self._index.condition_values(str(expr.left_operand))
            if values is None:
                return None
            return any(_same_value(value, str(v)) for v in values)
        literal = _flag_literal(expr.right_operand)
        if literal is None:
            return None
        if expr.operator == "EQUAL":
            return _same_value(value, literal)
        if expr.operator == "NOT_EQUAL":
            return not _same_value(value, literal)
        return None


def _flag_literal(text: Any) -> str | None:
    """The value of a quoted or integer literal, else None."""
    if not isinstance(text, str):
        return None
    literal = text.strip()
    if is_quoted_literal(literal):
        return unquote_literal(literal)
    if re.fullmatch(r"[+-]?\d+", literal):
        return literal
    return None


def _same_value(a: str, b: str) -> bool:
    """Whether two flag values are equal as COBOL compares them: numerically
    when both are integers, else with trailing spaces ignored."""
    if re.fullmatch(r"[+-]?\d+", a) and re.fullmatch(r"[+-]?\d+", b):
        return int(a) == int(b)
    return a.rstrip() == b.rstrip()


def _leaves_list(statement: Any) -> bool:
    """Whether *statement* always ends the statement list it sits in: a
    plain ``GO TO p``, ``GOBACK``, ``STOP RUN``, ``EXIT PARAGRAPH`` /
    ``EXIT SECTION``, or an ``EXEC CICS RETURN`` / ``XCTL`` / ``ABEND``
    (which leaves the program whenever it succeeds, and always does in a
    test that mocks it). Nothing after it in the same list runs on that pass.

    ``GO TO ... DEPENDING ON`` falls through when the index is out of
    range, ``EXIT PROGRAM`` is a no-op in a main program, ``STOP literal``
    waits and continues: none of them count."""
    if isinstance(statement, GoStatement):
        return bool(statement.target_paragraphs) and not statement.depending_on_variable
    if isinstance(statement, GobackStatement) or cics_exit_kind(statement):
        return True
    if isinstance(statement, StopStatement):
        return str(getattr(statement, "stop_type", "") or "").upper() == "RUN"
    if isinstance(statement, ExitStatement):
        return (statement.exit_type or "").upper() in ("PARAGRAPH", "SECTION")
    return False


def _strings_in(value: Any) -> Iterable[str]:
    """Every string in a ``to_dict()`` tree, keys excluded."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings_in(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings_in(item)


def _may_skip_rest(statement: Any, *, performed_body: bool) -> bool:
    """Whether *statement* may skip what follows it in its paragraph or
    PERFORMed range while the run still reaches a decision after it
    (:meth:`_Carriers._last_response`). NEXT SENTENCE always may; in a
    *performed_body*, so may any GO TO, EXIT (other than a plain no-op
    ``EXIT``), GOBACK or STOP."""
    if isinstance(statement, NextSentenceStatement):
        return True
    if not performed_body:
        return False
    if isinstance(statement, (GoStatement, GobackStatement, StopStatement)):
        return True
    return isinstance(statement, ExitStatement) and bool(statement.exit_type)


def _arm_leaves(statements: list[Any]) -> bool:
    """Whether running this arm's statements always leaves the list the
    branch sits in -- an exit statement at the arm's top level, or a nested
    IF/EVALUATE every one of whose arms (implicit ones included) leaves."""
    for statement in statements or []:
        if _leaves_list(statement):
            return True
        arms = _branch_arms(statement)
        if arms and all(_arm_leaves(body) for _, body in arms):
            return True
    return False


def _branch_arms(statement: Any) -> list[tuple[str, list[Any]]]:
    """Every arm of an IF / EVALUATE as ``(arm_id, statements)``, with an
    absent ELSE / WHEN OTHER as an empty arm (it runs nothing and falls
    through). Empty for any other statement."""
    if isinstance(statement, IfStatement):
        return [
            ("THEN", list(statement.then_statements or [])),
            ("ELSE", list(statement.else_statements or [])),
        ]
    if isinstance(statement, EvaluateStatement):
        arms = [
            (f"WHEN_{index}", list(group[-1].statements or []))
            for index, group in enumerate(statement.when_groups(), start=1)
        ]
        default = statement.default_when
        arms.append(("WHEN_OTHER", list(default.statements) if default else []))
        return arms
    return []


#: Joins the arm ids of a guard with several staying arms (`_guard_arm`).
GUARD_ALTERNATIVES = "|"


def _guard_arm(statement: Any) -> str | None:
    """The one arm of *statement* that does not leave its statement list,
    when every other arm does: the statements after it in the list run only
    when that arm was taken (``IF X NOT = 'V' ... GO TO EXIT-PARA END-IF``
    guards everything below it with the ELSE arm). ``None`` when several
    arms fall through (a disjunction the path model cannot carry) or none
    does."""
    arms = _branch_arms(statement)
    staying = [arm_id for arm_id, body in arms if not _arm_leaves(body)]
    if len(arms) > 1 and len(staying) == 1:
        return staying[0]
    if 1 < len(staying) < len(arms):
        # Several arms fall through and at least one leaves (`WHEN OTHER
        # ... STOP RUN`): what follows runs on any of the staying arms, a
        # disjunction joined as one arm id the planner reads as alternatives
        # (`WHEN_1|WHEN_2`). Leaving it out let a case for a later branch
        # take the STOP RUN arm while reported verified (bug hunt
        # 2026-11-05, round 2).
        return GUARD_ALTERNATIVES.join(staying)
    return None


def _walk_list(
    paragraph_name: str,
    statements: list[Any],
    enclosing: tuple[tuple[str, str], ...],
    *,
    guards: bool = False,
    transparent: Any = None,
) -> Any:
    """Yield `(paragraph_name, statement, enclosing)`, where `enclosing` is
    the chain of `(branch_id, arm_id)` pairs -- outermost first -- whose arms
    must all be taken for `statement` to execute.

    With *guards*, the chain also holds every earlier branch in the same
    statement list whose other arms all leave the list (`_guard_arm`): a
    statement below ``IF RC NOT = 0 GO TO 9000-EXIT END-IF`` runs only on
    that IF's ELSE arm, exactly as if it were nested inside it."""
    for statement in statements:
        yield paragraph_name, statement, enclosing
        is_branch = isinstance(
            statement, (IfStatement, EvaluateStatement, SearchStatement)
        )
        branch_id = (
            _branch_id(paragraph_name, statement.location) if is_branch else None
        )
        for arm_id, nested in _nested_statement_lists(statement):
            deeper = (
                enclosing + ((branch_id, arm_id),)
                if arm_id is not None and branch_id is not None
                else enclosing
            )
            yield from _walk_list(
                paragraph_name, nested, deeper, guards=guards, transparent=transparent
            )
        if guards and branch_id is not None:
            guard = _guard_arm(statement)
            if guard is not None and not (
                transparent is not None and transparent(statement, guard)
            ):
                enclosing = enclosing + ((branch_id, guard),)


def _record_transfer_site(
    statement: Any,
    paragraph_name: str,
    enclosing: tuple[tuple[str, str], ...],
    report: ConstraintReport,
    loops: tuple[str, ...] = (),
) -> None:
    """Record *statement* as a `TransferSite` when it is an out-of-line
    ``PERFORM p [THRU q]`` (its first paragraph: the rest of a THRU range is
    reached by falling through) or a ``GO TO``."""
    line = statement.location.line if getattr(statement, "location", None) else None
    if isinstance(statement, PerformStatement) and statement.target_paragraph:
        targets, kind = [statement.target_paragraph], "PERFORM"
    elif isinstance(statement, GoStatement) and statement.target_paragraphs:
        targets = list(statement.target_paragraphs)
        kind = "GOTO_DEPENDING" if statement.depending_on_variable else "GOTO"
    else:
        return
    for target in targets:
        report.transfer_sites.append(
            TransferSite(paragraph_name, target, kind, enclosing, line, loops)
        )


def _file_organization(facts: Any) -> str | None:
    """`StatementSite.organization` of one file's `FileFacts`."""
    if facts is None:
        return None
    organization = " ".join(str(facts.organization or "").upper().split())
    if "INDEXED" in organization:
        return "INDEXED"
    if "RELATIVE" in organization:
        return "RELATIVE"
    if "SEQUENTIAL" in organization:
        return "SEQUENTIAL"
    if not organization and not facts.record_key and not facts.relative_key:
        # No ORGANIZATION clause: the COBOL default, sequential.
        return "SEQUENTIAL"
    return None


def _duplicate_keys(facts: Any) -> set[str]:
    return {
        str(key.get("key", "")).upper()
        for key in facts.alternate_keys
        if key.get("duplicates_allowed")
    }


def _is_sequential_read(statement: IOReadStatement, facts: Any) -> bool:
    """A READ NEXT / PREVIOUS, or a READ of a file accessed sequentially."""
    mode = str(statement.access_mode or "").upper()
    if mode in ("NEXT", "PREVIOUS"):
        return True
    return not statement.key_name and (
        str(facts.access_mode or "").upper() == "SEQUENTIAL"
    )


class _KeyOfReference:
    """Which key each sequential READ of an indexed file reads by.

    The key of reference is the prime key after an OPEN, and whatever key
    the last ``START`` (``KEY IS``, the prime key when omitted) or random
    ``READ ... KEY IS`` named. Tracked in source order within a paragraph;
    a sequential READ with none before it in its paragraph takes the one
    key every START / keyed READ of the file in the program names (the
    prime key when there are none), and is left untracked (`None`) when
    they name different keys."""

    def __init__(self, procedure: CobolDivision, index: ProgramLayoutIndex) -> None:
        self._index = index
        named: dict[str, set[str]] = {}
        for _, statement, _ in _walk_statements(procedure):
            setting = self._sets(statement)
            if setting is not None:
                named.setdefault(setting[0], set()).add(setting[1])
        self._program_wide = named
        self._current: dict[str, str] = {}

    def _prime(self, file_name: str) -> str:
        facts = self._index.file_facts(file_name)
        return str(facts.record_key or "").upper() if facts is not None else ""

    def _sets(self, statement: Any) -> tuple[str, str] | None:
        """``(file, key)`` when the statement sets the key of reference."""
        if isinstance(statement, IOStartStatement) and statement.file_name:
            file_name = statement.file_name.upper()
            key = str(statement.key_name or "").upper() or self._prime(file_name)
            return file_name, key
        if (
            isinstance(statement, IOReadStatement)
            and statement.file_name
            and statement.key_name
            and str(statement.access_mode or "").upper() not in ("NEXT", "PREVIOUS")
        ):
            return statement.file_name.upper(), statement.key_name.upper()
        return None

    def start_paragraph(self) -> None:
        self._current = {}

    def key_for(self, statement: IOReadStatement) -> str | None:
        """The key of reference of a sequential READ, or None untracked."""
        file_name = str(statement.file_name or "").upper()
        if file_name in self._current:
            return self._current[file_name]
        named = self._program_wide.get(file_name)
        if not named:
            return self._prime(file_name)
        return next(iter(named)) if len(named) == 1 else None

    def visit(self, statement: Any) -> None:
        """Record a statement walked in source order."""
        setting = self._sets(statement)
        if setting is not None:
            self._current[setting[0]] = setting[1]


def _statement_file(statement: Any, index: ProgramLayoutIndex) -> str | None:
    """The file a READ / WRITE / REWRITE / DELETE / START acts on."""
    file_name = getattr(statement, "file_name", None)
    if isinstance(file_name, str) and file_name:
        return file_name.upper()
    record_name = getattr(statement, "record_name", None)
    if isinstance(record_name, str) and record_name:
        record = record_name.upper()
        for name in index.file_names():
            facts = index.file_facts(name)
            if facts is not None and record in (r.upper() for r in facts.record_names):
                return name.upper()
    return None


def _duplicate_key_status(
    statement: Any, index: ProgramLayoutIndex, keys: _KeyOfReference
) -> bool:
    """`StatementSite.duplicate_key` of one statement."""
    file_name = _statement_file(statement, index)
    facts = index.file_facts(file_name) if file_name else None
    if facts is None:
        return False
    duplicates = _duplicate_keys(facts)
    if not duplicates:
        return False
    if not isinstance(statement, IOReadStatement):
        # A WRITE / REWRITE that adds a duplicate alternate key value.
        return isinstance(statement, (IOWriteStatement, IORewriteStatement))
    if _is_sequential_read(statement, facts):
        key = keys.key_for(statement)
        return key is not None and key in duplicates
    return str(statement.key_name or "").upper() in duplicates


def _open_modes(statement: Any) -> tuple[tuple[str, str], ...]:
    if not isinstance(statement, IOOpenStatement):
        return ()
    modes = {str(k).upper(): str(v).upper() for k, v in statement.file_modes.items()}
    default = str(statement.open_mode or "").upper()
    return tuple(
        (name.upper(), modes.get(name.upper(), default))
        for name in statement.file_names
        if name
    )


_AGGREGATE = re.compile(r"^(?:COUNT|SUM|AVG|MIN|MAX)\s*\(", re.IGNORECASE)


def _always_one_row(statement: Any) -> bool:
    """A SELECT INTO of aggregates alone with no GROUP BY (Db2 returns one
    row on an empty table, a count of 0)."""
    raw = str(getattr(statement, "sql_text", "") or "")
    # a literal (``WHERE NOTE = ' HAVING '``) holds no clause
    text = " ".join(_SQL_LITERAL.sub("''", raw).upper().split())
    columns = getattr(statement, "select_columns", None) or []
    if not text.startswith("SELECT") or " INTO " not in text or not columns:
        return False
    if " GROUP BY " in text or " HAVING " in text:
        return False  # HAVING can refuse the one row: SQLCODE +100
    return all(
        _AGGREGATE.match(str(column).strip()) and not _WINDOW.search(str(column))
        for column in columns
    )


#: A SQL string literal or delimited identifier, quotes doubled inside.
_SQL_LITERAL = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"")

#: ``COUNT(*) OVER (...)``: a window function adds no row to an empty table.
_WINDOW = re.compile(r"\)\s*OVER\s*\(", re.IGNORECASE)


def _statement_sites(
    procedure_division: CobolDivision,
    boundary_report: BoundaryReport,
    index: ProgramLayoutIndex,
    loops_of: Any = None,
) -> dict[int, StatementSite]:
    """`StatementSite` of every boundary statement, by line (the first
    statement on a line wins); *loops_of* gives its `StatementSite.loops`."""
    lines = {b.ref.line for b in boundary_report.boundaries if b.ref.line}
    sites: dict[int, StatementSite] = {}
    if not lines:
        return sites
    keys = _KeyOfReference(procedure_division, index)

    def walk(
        paragraph: str,
        statements: list[Any],
        enclosing: tuple[tuple[str, str], ...],
        handlers: tuple[tuple[int, str], ...],
    ) -> None:
        for statement in statements:
            location = getattr(statement, "location", None)
            line = location.line if location is not None else None
            if line in lines and line not in sites:
                file_name = _statement_file(statement, index)
                sites[line] = StatementSite(
                    paragraph,
                    enclosing,
                    handlers,
                    _duplicate_key_status(statement, index, keys),
                    _file_organization(
                        index.file_facts(file_name) if file_name else None
                    ),
                    _open_modes(statement),
                    loops_of(statement) if loops_of is not None else (),
                    _always_one_row(statement),
                )
            keys.visit(statement)
            is_branch = isinstance(
                statement, (IfStatement, EvaluateStatement, SearchStatement)
            )
            branch_id = _branch_id(paragraph, location) if is_branch else None
            clause_lists = {
                id(getattr(statement, attr, None)): attr.removesuffix("_clause").upper()
                for attr in _HANDLER_CLAUSES
                if getattr(statement, attr, None)
            }
            for arm_id, nested in _nested_statement_lists(statement):
                deeper = (
                    enclosing + ((branch_id, arm_id),)
                    if arm_id is not None and branch_id is not None
                    else enclosing
                )
                clause = clause_lists.get(id(nested))
                outer = (
                    handlers + ((line, clause),)
                    if clause is not None and line is not None and not is_branch
                    else handlers
                )
                walk(paragraph, nested, deeper, outer)

    for paragraph in all_paragraphs(procedure_division):
        keys.start_paragraph()
        walk(paragraph.paragraph_name, paragraph.statements, (), ())
    return sites


def _branch_id(paragraph_name: str | None, location: SourceLocation | None) -> str:
    line = location.line if location else "?"
    column = location.column if location else "?"
    return f"{paragraph_name or '?'}@{line}:{column}"


__all__ = [
    "LOOP_ENTRY_ARM",
    "FieldConstraint",
    "CorrelationConstraint",
    "SequenceConstraint",
    "BranchConstraints",
    "ConstraintReport",
    "TransferSite",
    "StatementSite",
    "ConstraintExtractor",
]


def _leaf_name(text: str) -> str:
    """``SQLCODE OF SQLCA`` / ``SQLCA.SQLCODE`` -> ``SQLCODE``."""
    return bare_item_name(text).rsplit(".", 1)[-1].strip()


def _is_exec_sql(statement: Any) -> bool:
    """Whether *statement* is an EXEC SQL statement (``ExecSQLStatement``,
    or a specific SQL model such as ``FetchStatement``: all carry
    ``sql_type``)."""
    return getattr(statement, "sql_type", None) is not None
